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
                  "players": len(players), "processed_at": now}, "$unset": {"error": ""}},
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
            if await _is_recorded(db, gid):
                continue
            try:
                bx = await asyncio.to_thread(boxscore_fn, gid)
                players = _flatten_boxscore(bx)
                await _apply_player_updates(db, gid, g.get("gameType"), g.get("gameState"), players)
                await record_game(db, g, ds, players, now)
                summary["games"] += 1
                summary["players"] += len(players)
            except Exception as e:
                attempts = await _note_failure(db, gid, ds, str(e))
                logger.warning("catch-up: game %s (%s) failed, attempt %s: %s", gid, ds, attempts, e)
                summary["failed"].append({"game_id": gid, "date": ds, "attempts": attempts})
                if attempts < MAX_ATTEMPTS:
                    day_ok = False                  # hold the cursor here and retry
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
    await db.system_state.update_one({"_id": "game_catchup"}, {"$set": {"latest": summary}}, upsert=True)
    return summary


async def game_catchup_loop(db, interval_sec: int = DEFAULT_INTERVAL_SEC, first_delay: int = 10):
    """Runs shortly after startup (so a restart heals what it missed), then
    every few minutes. When caught up a run makes no network calls."""
    logger.info("Game catch-up worker started (interval=%ss)", interval_sec)
    await asyncio.sleep(first_delay)
    while True:
        try:
            result = await catch_up(db)
            if result["games"]:
                logger.info("Game catch-up: %s games / %s days (through %s)", result["games"], result["days"], result["through"])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("game catch-up loop error: %s", e)
        await asyncio.sleep(interval_sec)
