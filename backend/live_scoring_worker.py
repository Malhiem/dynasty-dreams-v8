"""Live NHL playoff/regular-season scoring worker.

Periodically polls nhlpy for today's games. For any LIVE / OFF / CRIT game, it
pulls the boxscore and updates per-player cumulative stats in the `players`
collection, plus records per-team fantasy point deltas in `live_scoring`.
Fires Socket.IO `live_scoring_update` events to all connected clients.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from bson import ObjectId

from services.live_scoring_schedule import (
    FINISHED_STATES, first_final_time, next_poll_delay, should_refetch_finished,
)

logger = logging.getLogger("live_scoring")

POLL_INTERVAL_SEC = 60
ACTIVE_GAME_STATES = {"LIVE", "CRIT", "OFF", "FINAL"}


def _toi_to_minutes(toi: Optional[str]) -> float:
    if not toi or not isinstance(toi, str):
        return 0.0
    try:
        m, s = toi.split(":")
        return float(m) + float(s) / 60.0
    except Exception:
        return 0.0


def _flatten_boxscore(bx: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Convert an NHL boxscore into a flat list of player stat dicts."""
    out: List[Dict[str, Any]] = []
    ps = bx.get("playerByGameStats") or {}
    for side in ("homeTeam", "awayTeam"):
        team = ps.get(side, {}) or {}
        team_abbrev = (bx.get(side.replace("Team", "Team"), {}) or {}).get("abbrev")
        for bucket in ("forwards", "defense"):
            for p in team.get(bucket, []) or []:
                out.append({
                    "nhl_id": p.get("playerId"),
                    "name": (p.get("name") or {}).get("default"),
                    "team_abbrev": team_abbrev,
                    "is_goalie": False,
                    "goals": int(p.get("goals", 0) or 0),
                    "assists": int(p.get("assists", 0) or 0),
                    "shots": int(p.get("sog", 0) or 0),
                    "plus_minus": int(p.get("plusMinus", 0) or 0),
                    "penalty_minutes": int(p.get("pim", 0) or 0),
                    "hits": int(p.get("hits", 0) or 0),
                    "blocked_shots": int(p.get("blockedShots", 0) or 0),
                    "toi": _toi_to_minutes(p.get("toi")),
                    "power_play_goals": int(p.get("powerPlayGoals", 0) or 0),
                    "short_handed_goals": int(p.get("shorthandedGoals", 0) or 0),
                })
        for g in team.get("goalies", []) or []:
            saves = int(g.get("saves", 0) or 0)
            sa = int(g.get("shotsAgainst", 0) or 0)
            out.append({
                "nhl_id": g.get("playerId"),
                "name": (g.get("name") or {}).get("default"),
                "team_abbrev": team_abbrev,
                "is_goalie": True,
                "saves": saves,
                "goals_against": max(0, sa - saves),
                "decision": g.get("decision"),  # W/L/O
                "wins": 1 if g.get("decision") == "W" else 0,
                "losses": 1 if g.get("decision") == "L" else 0,
                "overtime_losses": 1 if g.get("decision") == "O" else 0,
                "shutouts": 1 if (g.get("decision") == "W" and sa - saves == 0) else 0,
                "toi": _toi_to_minutes(g.get("toi")),
            })
    return out


async def _apply_player_updates(db, game_id: int, gm_type: int, game_state: str,
                                players: List[Dict[str, Any]]):
    """Upsert live stat deltas into the `players` collection (keyed by nhl_id).

    We write to a `live_stats` sub-document keyed by game_id so repeated polls
    for the same game overwrite cleanly (idempotent). An aggregated
    `playoff_totals` field sums all playoff games for quick fantasy scoring.
    """
    now = datetime.now(timezone.utc)
    is_playoff = gm_type == 3

    for p in players:
        if not p.get("nhl_id"):
            continue
        key = f"live_stats.{game_id}"
        update = {
            "$set": {
                key: {
                    **{k: v for k, v in p.items() if k not in ("nhl_id",)},
                    "game_id": game_id,
                    "game_state": game_state,
                    "game_type": gm_type,
                    "is_playoff": is_playoff,
                    "updated_at": now,
                },
                "live_updated_at": now,
                "last_synced_at": now,
            }
        }
        await db.players.update_one({"nhl_id": p["nhl_id"]}, update)


def _as_utc(value):
    """Mongo hands datetimes back without a timezone; the game dates we compare
    them to carry one. Treat stored values as UTC so the comparison cannot raise."""
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _fantasy_points_from_live(live: Dict[str, Any], is_goalie: bool) -> float:
    """Use the Dynastats Fantasy Sports default scoring weights against live deltas."""
    if is_goalie:
        return round(
            (live.get("wins", 0) or 0) * 5
            + (live.get("losses", 0) or 0) * -2
            + (live.get("saves", 0) or 0) * 0.2
            + (live.get("goals_against", 0) or 0) * -1
            + (live.get("shutouts", 0) or 0) * 3,
            2,
        )
    return round(
        (live.get("goals", 0) or 0) * 3
        + (live.get("assists", 0) or 0) * 2
        + (live.get("plus_minus", 0) or 0) * 1
        + (live.get("penalty_minutes", 0) or 0) * -0.5
        + (live.get("power_play_goals", 0) or 0) * 1
        + (live.get("short_handed_goals", 0) or 0) * 2
        + (live.get("shots", 0) or 0) * 0.5,
        2,
    )


async def _recompute_team_live_totals(db):
    """Aggregate each team's live playoff points and store on `teams.live_points`.

    Iter 105: When a league has `differentiate_goalie_scoring` enabled, the goalie
    contribution is adjusted per `goalie_scoring_method`:
      • cumulative         → sum of all goalie games (default fallback)
      • average_multiplied → mean(goalie_fpts) × `goalie_avg_multiplier_count`
      • best_x             → sum of the top-N goalie game scores
      • daily_lock         → only goalie-games on days where the goalie was the
                             team's locked starter (uses `team.goalie_daily_lock`
                             map keyed by ISO date → player_id); falls back to
                             cumulative when the map is empty.
    `goalie_gp_limit_enabled` caps the count of goalie games actually applied.
    """
    all_players = await db.players.find(
        {"live_stats": {"$exists": True}},
        {"_id": 1, "nhl_id": 1, "player_type": 1, "position": 1, "live_stats": 1},
    ).to_list(10000)

    # Compute per-player {gid: fpts} maps so we can re-aggregate per league rules.
    player_game_fpts: Dict[str, Dict[str, float]] = {}
    player_is_goalie: Dict[str, bool] = {}
    for p in all_players:
        is_g = p.get("player_type") == "goalie" or p.get("position") == "G"
        per_game: Dict[str, float] = {}
        for gid, live in (p.get("live_stats") or {}).items():
            per_game[gid] = _fantasy_points_from_live(live, is_g)
        pid = str(p["_id"])
        player_game_fpts[pid] = per_game
        player_is_goalie[pid] = is_g

    # Index leagues so we can apply per-league goalie rules.
    leagues_by_id: Dict[str, Dict[str, Any]] = {
        str(L["_id"]): L
        async for L in db.leagues.find({}, {
            "differentiate_goalie_scoring": 1,
            "goalie_scoring_method": 1,
            "goalie_best_x_count": 1,
            "goalie_avg_multiplier_count": 1,
            "goalie_gp_limit_enabled": 1,
            "goalie_gp_limit": 1,
            "current_week": 1,
        })
    }

    teams = await db.teams.find(
        {},
        {"_id": 1, "league_id": 1, "roster": 1, "name": 1, "goalie_daily_lock": 1, "live_stats_game_dates": 1},
    ).to_list(1000)

    # Pre-load scoring rosters for each (league, week) pair so we use
    # historical ownership instead of the live roster.
    from utils.scoring_roster import get_scoring_roster

    # Pre-load game_id → date mapping for per-game ownership checks
    all_game_ids_int = []
    for pid_games in player_game_fpts.values():
        for gid_str in pid_games:
            try:
                all_game_ids_int.append(int(gid_str))
            except (ValueError, TypeError):
                pass
    _game_date_cache: dict[int, str] = {}  # gid_int → "YYYY-MM-DD"
    if all_game_ids_int:
        async for g in db.games.find(
            {"nhl_game_id": {"$in": list(set(all_game_ids_int))}},
            {"nhl_game_id": 1, "date": 1},
        ):
            _game_date_cache[g["nhl_game_id"]] = str(g.get("date", "")).split("T")[0]

    # Pre-load ownership periods per league for per-game checks
    from datetime import datetime as _dt
    _ownership_cache: dict[str, list[tuple]] = {}  # f"{pid}:{lid}" → [(acquired, released)]
    async for op in db.player_ownership_periods.find({}):
        key = f"{op['player_id']}:{op['league_id']}"
        _ownership_cache.setdefault(key, []).append(
            (_as_utc(op["acquired_at"]), _as_utc(op.get("released_at")))
        )

    def _owned_at_game(pid: str, lid: str, game_date_str: str) -> bool:
        """Quick in-memory ownership check for a game date."""
        key = f"{pid}:{lid}"
        spans = _ownership_cache.get(key)
        if not spans:
            return True  # No ownership data → assume owned (backward compat)
        try:
            gd = _dt.fromisoformat(game_date_str).replace(tzinfo=timezone.utc)
        except Exception:
            return True
        for acquired, released in spans:
            if acquired <= gd and (released is None or released > gd):
                return True
        return False

    team_deltas = []
    for t in teams:
        league = leagues_by_id.get(str(t.get("league_id") or "")) or {}
        diff_goalies = bool(league.get("differentiate_goalie_scoring"))
        method = league.get("goalie_scoring_method") or "cumulative"
        best_x = int(league.get("goalie_best_x_count") or 4)
        avg_mult = int(league.get("goalie_avg_multiplier_count") or 3)
        gp_cap_on = bool(league.get("goalie_gp_limit_enabled"))
        gp_cap = int(league.get("goalie_gp_limit") or 0)
        daily_lock = t.get("goalie_daily_lock") or {}
        locked_player_ids = set(daily_lock.values())

        tid = str(t["_id"])
        lid = str(t.get("league_id") or "")

        fpts = 0.0
        for pid in (t.get("roster") or []):
            games = player_game_fpts.get(pid, {})
            if not games:
                continue

            # Filter games by ownership at game date
            owned_games: dict[str, float] = {}
            for gid_str, gfpts in games.items():
                try:
                    gid_int = int(gid_str)
                except (ValueError, TypeError):
                    owned_games[gid_str] = gfpts
                    continue
                date_str = _game_date_cache.get(gid_int, "")
                if not date_str:
                    owned_games[gid_str] = gfpts  # Can't check → assume owned
                    continue
                if _owned_at_game(pid, lid, date_str):
                    owned_games[gid_str] = gfpts

            if not owned_games:
                continue

            if not diff_goalies or not player_is_goalie.get(pid):
                fpts += sum(owned_games.values())
                continue
            # Goalie + differentiated scoring active
            scores = sorted(owned_games.values(), reverse=True)
            if method == "best_x":
                cap = min(best_x, len(scores))
                if gp_cap_on and gp_cap:
                    cap = min(cap, gp_cap)
                fpts += sum(scores[:cap])
            elif method == "average_multiplied":
                mean = (sum(scores) / len(scores)) if scores else 0.0
                fpts += round(mean * avg_mult, 2)
            elif method == "daily_lock":
                # Only games where THIS goalie was locked-in for that date
                if locked_player_ids and pid in locked_player_ids:
                    locked_dates = {d for d, plid in daily_lock.items() if plid == pid}
                    # Map game_id → date via `live_stats_game_dates` if present;
                    # fallback: count every game (treats daily_lock as a no-op cap).
                    game_dates = (t.get("live_stats_game_dates") or {})
                    matched = [
                        score for gid, score in owned_games.items()
                        if game_dates.get(gid) in locked_dates
                    ] or list(owned_games.values())
                    if gp_cap_on and gp_cap:
                        matched = sorted(matched, reverse=True)[:gp_cap]
                    fpts += sum(matched)
                else:
                    # No lock set → fall back to cumulative with optional cap
                    capped = sorted(scores, reverse=True)[:gp_cap] if (gp_cap_on and gp_cap) else scores
                    fpts += sum(capped)
            else:  # cumulative
                if gp_cap_on and gp_cap:
                    fpts += sum(scores[:gp_cap])
                else:
                    fpts += sum(scores)
        fpts = round(fpts, 2)
        await db.teams.update_one({"_id": t["_id"]}, {"$set": {"live_points": fpts}})
        team_deltas.append({
            "team_id": str(t["_id"]),
            "team_name": t.get("name", ""),
            "league_id": t["league_id"],
            "live_points": fpts,
        })
    return team_deltas


def _count_game(summary: Dict[str, Any], game: Dict[str, Any]) -> None:
    summary["games_processed"] += 1
    if game.get("type") == 3:
        summary["playoff_games"] += 1
    summary["games"].append(game)


async def run_once(db, sio=None):
    """Single poll cycle. Returns summary dict for logs/WebSocket broadcast."""
    async def unavailable_summary():
        state = await db.system_state.find_one({"_id": "live_scoring"})
        latest = dict((state or {}).get("latest") or {"date": None, "games": [], "games_processed": 0,
            "players_updated": 0, "playoff_games": 0, "polled_at": None})
        latest.pop("next_poll_sec", None)   # a failed poll retries at the normal pace
        latest.update(stale=True, error="NHL data unavailable")
        return latest

    try:
        from nhlpy import NHLClient
    except Exception as e:
        logger.warning("nhlpy not available: %s", e)
        return await unavailable_summary()

    client = NHLClient()
    try:
        sched = client.schedule.daily_schedule()
    except Exception as e:
        logger.warning("schedule fetch failed: %s", e)
        return await unavailable_summary()

    games = sched.get("games", []) or []
    todays_schedule = list(games)
    today = sched.get("date")
    active_games = [g for g in games if g.get("gameState") in ACTIVE_GAME_STATES]

    # Fallback: if no active games today, look at the previous day so the worker has
    # something meaningful to display during the demo window (offseason / day-off).
    if not active_games and sched.get("previousStartDate"):
        try:
            prev = client.schedule.daily_schedule(date=sched["previousStartDate"])
            games = prev.get("games", []) or []
            today = prev.get("date")
            active_games = [g for g in games if g.get("gameState") in ACTIVE_GAME_STATES]
        except Exception:
            pass

    summary = {
        "date": today,
        "polled_at": datetime.now(timezone.utc).isoformat(),
        "games_processed": 0,
        "players_updated": 0,
        "playoff_games": 0,
        "games": [],
    }

    now = datetime.now(timezone.utc)
    summary["next_poll_sec"] = next_poll_delay(todays_schedule, now)

    for g in active_games:
        gid = g.get("id")
        gtype = g.get("gameType")
        gstate = g.get("gameState")
        finished = gstate in FINISHED_STATES
        record = await db.live_scoring_finals.find_one({"_id": gid}) if finished and gid is not None else None
        if finished and record and not should_refetch_finished(record, now):
            # Already fetched; a finished game is only looked at again every few hours for a day.
            _count_game(summary, record["game"])
            continue
        try:
            bx = client.game_center.boxscore(game_id=gid)
        except Exception as e:
            logger.debug("boxscore failed %s: %s", gid, e)
            continue

        players = _flatten_boxscore(bx)
        await _apply_player_updates(db, gid, gtype, gstate, players)
        if gstate in ("FINAL", "OFF") and gtype in (2, 3) and today:
            # A finished game goes in the ledger the catch-up reads, so it is
            # never fetched twice and its date is known to matchup scoring.
            try:
                from services.game_catchup import record_game
                await record_game(db, g, str(today), players)
            except Exception as e:
                logger.warning("could not record finished game %s: %s", gid, e)
        game_summary = {
            "id": gid,
            "state": gstate,
            "type": gtype,
            "is_playoff": gtype == 3,
            "away": g.get("awayTeam", {}).get("abbrev"),
            "home": g.get("homeTeam", {}).get("abbrev"),
            "away_score": (bx.get("awayTeam", {}) or {}).get("score"),
            "home_score": (bx.get("homeTeam", {}) or {}).get("score"),
        }
        summary["players_updated"] += len(players)
        _count_game(summary, game_summary)
        if finished and gid is not None:
            await db.live_scoring_finals.update_one(
                {"_id": gid},
                {"$set": {"last_checked_at": now, "game": game_summary},
                 "$setOnInsert": {"first_final_at": first_final_time(g, now)}},
                upsert=True,
            )

    team_totals = await _recompute_team_live_totals(db)
    summary["team_totals_updated"] = len(team_totals)

    # Cache the latest summary for the read API
    await db.system_state.update_one(
        {"_id": "live_scoring"},
        {"$set": {"latest": summary, "updated_at": datetime.now(timezone.utc)}},
        upsert=True,
    )

    if sio is not None:
        try:
            await sio.emit("live_scoring_update", summary)
        except Exception as e:
            logger.debug("sio emit failed: %s", e)

    return summary


async def _take_weekly_tank_snapshots(db) -> int:
    """Iter 169 — Hook the live scoring worker to take weekly tank
    snapshots. For each active league we check the most recent
    `tank_monitor_weekly` snapshot; if ≥ 7 days have passed (or none
    exists), we compute the current per-team breakdown and upsert it.

    Returns the number of leagues for which a fresh snapshot was
    written this tick.
    """
    from datetime import datetime, timezone, timedelta
    from routes.monitors import _current_tank_rows
    snapshots_written = 0
    now = datetime.now(timezone.utc)
    week_ago = now - timedelta(days=7)
    # Walk every league: a fixed-size to_list() cap would silently skip
    # snapshots for leagues past it as the platform grows.
    async for league in db.leagues.find({}):
        lid = str(league["_id"])
        # Find latest snapshot week for this league
        latest = await db.tank_monitor_weekly.find_one(
            {"league_id": lid}, sort=[("week", -1)]
        )
        if latest:
            try:
                last_at = datetime.fromisoformat(latest.get("snapshot_at", "").replace("Z", "+00:00"))
                if last_at.tzinfo is None:
                    last_at = last_at.replace(tzinfo=timezone.utc)
                if last_at > week_ago:
                    continue  # snapshotted within the last 7 days
                next_week = (latest.get("week", 0) or 0) + 1
            except Exception:
                next_week = (latest.get("week", 0) or 0) + 1
        else:
            next_week = 1
        # Build the snapshot
        try:
            rows = await _current_tank_rows(lid)
        except Exception:
            continue
        if not rows:
            continue
        await db.tank_monitor_weekly.update_one(
            {"league_id": lid, "week": next_week},
            {"$set": {
                "league_id": lid,
                "week": next_week,
                "teams": rows,
                "snapshot_at": now.isoformat(),
                "auto_captured": True,
            }},
            upsert=True,
        )
        snapshots_written += 1
        logger.info("Tank snapshot written: league=%s week=%s teams=%s", lid, next_week, len(rows))
    return snapshots_written


async def live_scoring_loop(db, sio=None, interval_sec: int = POLL_INTERVAL_SEC):
    logger.info("Live scoring worker started (interval=%ss)", interval_sec)
    while True:
        delay = interval_sec
        try:
            summary = await run_once(db, sio)
            delay = summary.get("next_poll_sec") or interval_sec
            logger.info(
                "Live poll: %s games (%s playoff) / %s players, %s team totals",
                summary.get("games_processed", 0),
                summary.get("playoff_games", 0),
                summary.get("players_updated", 0),
                summary.get("team_totals_updated", 0),
            )
            # Iter 169 — opportunistic weekly tank-monitor snapshot.
            # Runs every poll tick but only writes when ≥ 7 days have
            # passed for a given league, so it's cheap during normal
            # operation and self-heals if the worker was paused.
            try:
                written = await _take_weekly_tank_snapshots(db)
                if written:
                    logger.info("Wrote %s tank-monitor weekly snapshots", written)
            except Exception as e:
                logger.exception("Weekly tank snapshot failed: %s", e)
        except asyncio.CancelledError:
            logger.info("Live scoring worker cancelled")
            raise
        except Exception as e:
            logger.exception("Live scoring poll failed: %s", e)
        await asyncio.sleep(delay)
