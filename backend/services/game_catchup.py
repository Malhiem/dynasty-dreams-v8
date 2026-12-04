"""Catch-up for games the live worker never saw.

The live worker only looks at today's schedule (or yesterday's when nothing is
active), so a day it was down, a deploy mid-evening, or a game that finished
after its last poll left no per-game record, and matchup/roto scoring for that
day was silently short.

This walks the schedule from a saved cursor up to yesterday, and for every
finished regular-season or playoff game it has not recorded, pulls the box
score and writes the same per-game records the live worker writes
(`players.live_stats.{game_id}`), plus the `games` row (the date matchup
scoring uses to decide who owned a player that day). Everything is keyed by
game id, so running it twice, or alongside the live worker, changes nothing.

`processed_games` is the ledger: one row per finished game we hold, written by
both this module and the live worker. A game whose box score keeps failing is
retried a few times and then marked `failed` so one bad game cannot hold up
every later day; it shows up in the run summary and `/admin/health-deep`.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from zoneinfo import ZoneInfo

from services.season_totals import season_for

logger = logging.getLogger("game_catchup")

FINAL_STATES = {"FINAL", "OFF"}
TRACKED_GAME_TYPES = {2, 3}          # regular season, playoffs (not preseason)
MAX_ATTEMPTS = 5
WAIT_FOR_UNFINISHED_DAYS = 2          # how long an unfinished game holds its day open
RECHECK_DAYS = 3                      # finished games this recent are re-read for NHL corrections
RECHECK_EVERY_HOURS = 6
MAX_RECHECKS = 4                      # per game, so a settled game stops costing calls
FETCH_CONCURRENCY = int(os.environ.get("GAME_CATCHUP_CONCURRENCY", "4"))
BACKFILL_PAUSE_SEC = 5                # between runs while still working off a long gap
LEASE_TTL_SEC = 20 * 60
DEFAULT_INTERVAL_SEC = int(os.environ.get("GAME_CATCHUP_INTERVAL", str(10 * 60)))
MAX_DAYS_PER_RUN = int(os.environ.get("GAME_CATCHUP_DAYS_PER_RUN", "10"))


def season_floor(today: Optional[date] = None) -> date:
    """Earliest date worth scanning when there is no cursor: October 1st of the
    current season. Days before the first game return an empty schedule."""
    return date(season_for(today)["start_year"], 10, 1)


async def record_game(db, game: dict, game_date: str, players: List[dict], now: Optional[datetime] = None) -> None:
    """Store a finished game: its row in `games` and its ledger entry.

    `game` is a schedule entry. The per-player rows are written by the caller
    (the live worker and this module share `_apply_player_updates`)."""
    now = now or datetime.now(timezone.utc)
    gid = game.get("id")
    home, away = game.get("homeTeam") or {}, game.get("awayTeam") or {}
    day = datetime.fromisoformat(game_date).replace(tzinfo=timezone.utc)
    await db.games.update_one(
        {"nhl_game_id": gid},
        {"$set": {
            "nhl_game_id": gid, "season": game.get("season"), "game_type": game.get("gameType"),
            "date": game_date, "date_dt": day, "state": game.get("gameState"),
            "home_team_abbr": home.get("abbrev"), "home_team_score": home.get("score"),
            "away_team_abbr": away.get("abbrev"), "away_team_score": away.get("score"),
        }}, upsert=True)
    await db.processed_games.update_one(
        {"_id": gid},
        {"$set": {"date": game_date, "game_type": game.get("gameType"), "state": "final",
                  "players": len(players), "processed_at": now, "checked_at": now}, "$unset": {"error": ""}},
        upsert=True)


async def _is_recorded(db, gid) -> bool:
    row = await db.processed_games.find_one({"_id": gid}, {"state": 1, "attempts": 1})
    return bool(row) and (row.get("state") == "final" or (row.get("attempts") or 0) >= MAX_ATTEMPTS)


async def _note_failure(db, gid, game_date: str, error: str) -> int:
    row = await db.processed_games.find_one_and_update(
        {"_id": gid},
        {"$inc": {"attempts": 1}, "$set": {"date": game_date, "state": "failed", "error": error[:300]}},
        upsert=True, return_document=True)
    return row.get("attempts", 1)


def _default_schedule(client) -> Callable[[str], dict]:
    return lambda d: client.schedule.daily_schedule(date=d)


def _default_boxscore(client) -> Callable[[int], dict]:
    return lambda gid: client.game_center.boxscore(game_id=gid)


async def catch_up(
    db,
    *,
    client=None,
    schedule_fn: Optional[Callable[[str], dict]] = None,
    boxscore_fn: Optional[Callable[[int], dict]] = None,
    today: Optional[date] = None,
    max_days: int = MAX_DAYS_PER_RUN,
    pause: float = 0.25,
    now: Optional[datetime] = None,
    notify=None,
    rescore: bool = False,
) -> Dict[str, Any]:
    """Process finished games from the cursor up to yesterday, at most
    `max_days` days per run so a long gap is worked off gently over several runs."""
    from live_scoring_worker import _apply_player_updates, _flatten_boxscore

    # NHL schedule dates are Eastern; using UTC would call a day "over" at 7-8pm ET.
    today = today or datetime.now(ZoneInfo("America/Toronto")).date()
    now = now or datetime.now(timezone.utc)
    end = today - timedelta(days=1)

    state = await db.system_state.find_one({"_id": "game_catchup"}) or {}
    cursor = state.get("through")
    start = date.fromisoformat(cursor) + timedelta(days=1) if cursor else season_floor(today)
    recorded_dates: set = set()
    summary = {"from": start.isoformat(), "through": cursor, "days": 0, "games": 0, "players": 0,
               "failed": [], "waiting_on": [], "caught_up": False, "ran_at": now.isoformat()}
    if start > end:
        summary["caught_up"] = True
        return summary

    if schedule_fn is None or boxscore_fn is None:
        if client is None:
            from nhlpy import NHLClient
            client = NHLClient()
        schedule_fn = schedule_fn or _default_schedule(client)
        boxscore_fn = boxscore_fn or _default_boxscore(client)

    day, last_day = start, min(end, start + timedelta(days=max_days - 1))
    while day <= last_day:
        ds = day.isoformat()
        try:
            games = (await asyncio.to_thread(schedule_fn, ds)).get("games", []) or []
        except Exception as e:
            logger.warning("catch-up: schedule for %s failed: %s", ds, e)
            break                                   # cursor stays; retried next run
        day_ok = True
        ready = []
        for g in games:
            gid = g.get("id")
            if g.get("gameType") not in TRACKED_GAME_TYPES:
                continue
            if g.get("gameState") not in FINAL_STATES:
                # Not finished yet (a late west-coast game, say): do not move the
                # cursor past this day or the game is never picked up. A postponed
                # game, or one still unfinished days later, must not block forever.
                if g.get("gameScheduleState", "OK") == "OK" and (today - day).days <= WAIT_FOR_UNFINISHED_DAYS:
                    day_ok = False
                    summary["waiting_on"].append({"game_id": gid, "date": ds, "state": g.get("gameState")})
                continue
            if not await _is_recorded(db, gid):
                ready.append(g)

        # Box scores are fetched a few at a time (the calls are the slow part);
        # the writes then happen in order.
        gate = asyncio.Semaphore(max(1, FETCH_CONCURRENCY))

        async def fetch(game):
            async with gate:
                try:
                    return await asyncio.to_thread(boxscore_fn, game.get("id"))
                except Exception as e:  # reported per game below
                    return e

        fetched = await asyncio.gather(*[fetch(g) for g in ready])
        for g, bx in zip(ready, fetched):
            gid = g.get("id")
            try:
                if isinstance(bx, Exception):
                    raise bx
                players = _flatten_boxscore(bx)
                await _apply_player_updates(db, gid, g.get("gameType"), g.get("gameState"), players)
                await record_game(db, g, ds, players, now)
                summary["games"] += 1
                summary["players"] += len(players)
                recorded_dates.add(ds)
            except Exception as e:
                attempts = await _note_failure(db, gid, ds, str(e))
                logger.warning("catch-up: game %s (%s) failed, attempt %s: %s", gid, ds, attempts, e)
                summary["failed"].append({"game_id": gid, "date": ds, "attempts": attempts})
                if attempts < MAX_ATTEMPTS:
                    day_ok = False                  # hold the cursor here and retry
        if ready:
            await asyncio.sleep(pause)
        if not day_ok:
            break
        summary["through"] = ds
        summary["days"] += 1
        day += timedelta(days=1)

    summary["caught_up"] = bool(summary["through"]) and date.fromisoformat(summary["through"]) >= end
    if summary["through"] and summary["through"] != cursor:
        await db.system_state.update_one(
            {"_id": "game_catchup"}, {"$set": {"through": summary["through"], "updated_at": now}}, upsert=True)
    if recorded_dates and rescore:
        # Games that were missing from weeks already closed (a backfill) change those scores.
        try:
            from services.matchup_rescore import rescore_for_corrections
            summary["rescored"] = await rescore_for_corrections(db, recorded_dates, notify=notify)
        except Exception as e:
            logger.warning("re-scoring closed weeks after catch-up failed: %s", e)
    await db.system_state.update_one({"_id": "game_catchup"}, {"$set": {"latest": summary}}, upsert=True)
    return summary


_STAT_KEYS_IGNORED = {"nhl_id", "game_id", "game_state", "game_type", "is_playoff", "updated_at"}


async def recheck_recent(
    db,
    *,
    client=None,
    boxscore_fn: Optional[Callable[[int], dict]] = None,
    today: Optional[date] = None,
    pause: float = 0.25,
    now: Optional[datetime] = None,
    notify=None,
    rescore: bool = False,
) -> Dict[str, Any]:
    """Re-read box scores of games that finished in the last few days and write
    only the players whose numbers changed. The NHL fixes scoring (an assist
    moved, a goal credited to someone else) after the final horn; without this
    the per-game record we stored on the night would stay as it was.

    Each game is re-read at most `MAX_RECHECKS` times, `RECHECK_EVERY_HOURS`
    apart, and only while it is `RECHECK_DAYS` old or newer."""
    from live_scoring_worker import _apply_player_updates, _flatten_boxscore

    today = today or datetime.now(ZoneInfo("America/Toronto")).date()
    now = now or datetime.now(timezone.utc)
    summary = {"games_checked": 0, "games_corrected": 0, "players_corrected": 0, "failed": 0, "ran_at": now.isoformat()}
    corrected_dates: set = set()
    rows = await db.processed_games.find({
        "state": "final",
        "date": {"$gte": (today - timedelta(days=RECHECK_DAYS)).isoformat()},
        "rechecks": {"$not": {"$gte": MAX_RECHECKS}},
        "$or": [{"checked_at": {"$exists": False}},
                {"checked_at": {"$lte": now - timedelta(hours=RECHECK_EVERY_HOURS)}}],
    }).to_list(200)
    if not rows:
        return summary
    if boxscore_fn is None:
        if client is None:
            from nhlpy import NHLClient
            client = NHLClient()
        boxscore_fn = _default_boxscore(client)

    for row in rows:
        gid = row["_id"]
        try:
            bx = await asyncio.to_thread(boxscore_fn, gid)
            fresh = [p for p in _flatten_boxscore(bx) if p.get("nhl_id")]
            stored = {}
            async for doc in db.players.find({"nhl_id": {"$in": [p["nhl_id"] for p in fresh]}},
                                             {"nhl_id": 1, f"live_stats.{gid}": 1}):
                stored[doc["nhl_id"]] = (doc.get("live_stats") or {}).get(str(gid)) or {}
            changed = []
            for p in fresh:
                old = stored.get(p["nhl_id"], {})
                if any(old.get(k) != v for k, v in p.items() if k not in _STAT_KEYS_IGNORED):
                    changed.append(p)
            if changed:
                sample = next(iter(stored.values()), {})
                await _apply_player_updates(db, gid, row.get("game_type"), sample.get("game_state") or "OFF", changed)
                summary["games_corrected"] += 1
                summary["players_corrected"] += len(changed)
                if row.get("date"):
                    corrected_dates.add(row["date"])
                logger.info("stat correction: game %s, %s player(s)", gid, len(changed))
            await db.processed_games.update_one({"_id": gid}, {"$set": {"checked_at": now}, "$inc": {"rechecks": 1}})
            summary["games_checked"] += 1
        except Exception as e:
            summary["failed"] += 1
            logger.warning("recheck of game %s failed: %s", gid, e)
        await asyncio.sleep(pause)
    if corrected_dates and rescore:
        # Weeks already closed on these dates are scored again from the corrected stats.
        try:
            from services.matchup_rescore import rescore_for_corrections
            summary["rescored"] = await rescore_for_corrections(db, corrected_dates, notify=notify)
        except Exception as e:
            logger.warning("re-scoring closed weeks after corrections failed: %s", e)
    await db.system_state.update_one({"_id": "game_catchup"}, {"$set": {"latest_recheck": summary}}, upsert=True)
    return summary


async def game_catchup_loop(db, interval_sec: int = DEFAULT_INTERVAL_SEC, first_delay: int = 10, notify=None):
    """Runs shortly after startup (so a restart heals what it missed), then
    every few minutes. When caught up a run makes no network calls.

    Only one replica runs it at a time (see `worker_lease`). While there is a
    long gap to work off (the first deploy, or after downtime) the next run
    follows after a few seconds instead of waiting a whole interval."""
    from services import worker_lease

    logger.info("Game catch-up worker started (interval=%ss)", interval_sec)
    await asyncio.sleep(first_delay)
    gap = interval_sec * 0.8
    while True:
        delay = interval_sec
        try:
            async with worker_lease.held(db, "game_catchup", ttl_sec=LEASE_TTL_SEC, min_gap_sec=gap) as ok:
                if ok:
                    result = await catch_up(db, notify=notify, rescore=True)
                    if result["games"]:
                        logger.info("Game catch-up: %s games / %s days (through %s)", result["games"], result["days"], result["through"])
                    await recheck_recent(db, notify=notify, rescore=True)
                    if not result["caught_up"] and result["days"] and not result["failed"]:
                        delay, gap = BACKFILL_PAUSE_SEC, 0     # keep going: more days to do
                    else:
                        gap = interval_sec * 0.8
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("game catch-up loop error: %s", e)
        await asyncio.sleep(delay)
