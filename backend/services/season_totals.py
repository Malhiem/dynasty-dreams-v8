"""Season totals: the one place that writes a player's season stats.

Before this module nothing refreshed `players.goals`, `assists`, `wins` and the
rest after the seed script ran, so everything that reads them (trade
conditions, player lists, roto fallbacks) froze at the last seed.

`refresh_official_totals` pulls the NHL's season totals for every skater and
goalie in a few bulk calls and writes them onto the existing player rows with
`$set` (no deletes, no inserts, nothing outside the stat fields), stamps
`stats_updated_at` / `stats_source`, and mirrors the row into
`player_season_stats`. Official totals replace the stored ones outright, so a
stat correction fixes itself and live per-game records are never added on top.

Per-game records (`players.live_stats.{game_id}`, written by the live worker
and the game catch-up) drive matchup scoring; they are not summed into totals,
because the box score has no game-winning goals, power-play points,
short-handed points or faceoffs.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

from pymongo import UpdateOne

logger = logging.getLogger("season_totals")

DEFAULT_INTERVAL_SEC = int(os.environ.get("SEASON_TOTALS_INTERVAL", str(3 * 60 * 60)))

# Fields this module owns on a player document. Nothing else is touched.
SKATER_STAT_FIELDS = (
    "games_played", "goals", "assists", "points", "plus_minus", "penalty_minutes",
    "power_play_goals", "power_play_points", "short_handed_goals", "short_handed_points",
    "game_winning_goals", "overtime_goals", "shots", "shooting_pct",
    "even_strength_goals", "even_strength_points", "points_per_game", "toi_per_game",
    "faceoff_win_pct", "hits", "blocked_shots", "faceoffs_won",
)
GOALIE_STAT_FIELDS = (
    "games_played", "games_started", "goals", "assists", "points", "penalty_minutes",
    "wins", "losses", "overtime_losses", "ot_losses", "saves", "save_pct",
    "goals_against_avg", "goals_against", "shots_against", "shutouts", "toi_total",
)


# ── Season helpers ───────────────────────────────────────────────────────────
def season_for(today: Optional[date] = None) -> Dict[str, str]:
    """The NHL season a date falls in. The season turns over in July."""
    d = today or datetime.now(timezone.utc).date()
    start = d.year if d.month >= 7 else d.year - 1
    return {
        "id": f"{start}{start + 1}",                    # 20252026, what the NHL API takes
        "label": f"{start}-{start + 1}",                # 2025-2026, what players.season holds
        "short": f"{start}-{str(start + 1)[2:]}",       # 2025-26, what player_season_stats holds
        "start_year": start,
    }


def short_label(label: Optional[str]) -> Optional[str]:
    """'2025-2026' -> '2025-26'; already-short labels pass through."""
    if not label:
        return None
    parts = str(label).split("-")
    if len(parts) == 2 and len(parts[1]) == 4:
        return f"{parts[0]}-{parts[1][2:]}"
    return str(label)


# ── Turning NHL rows into our fields ─────────────────────────────────────────
def _num(v, default=0):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def _pct(v):
    return round(_num(v) * 100, 1) if v else 0


def skater_stats_from_raw(raw: dict, realtime: Optional[dict] = None, faceoffs: Optional[dict] = None) -> dict:
    """`raw` is a 'summary' row; `realtime` and `faceoffs` are the same player's
    rows from the other reports (hits/blocks, faceoff wins; field names checked against a real response). A missing report
    leaves those fields out, so they are not written (and not zeroed)."""
    out = {
        "games_played": _num(raw.get("gamesPlayed")),
        "goals": _num(raw.get("goals")),
        "assists": _num(raw.get("assists")),
        "points": _num(raw.get("points")),
        "plus_minus": _num(raw.get("plusMinus")),
        "penalty_minutes": _num(raw.get("penaltyMinutes")),
        "power_play_goals": _num(raw.get("ppGoals")),
        "power_play_points": _num(raw.get("ppPoints")),
        "short_handed_goals": _num(raw.get("shGoals")),
        "short_handed_points": _num(raw.get("shPoints")),
        "game_winning_goals": _num(raw.get("gameWinningGoals")),
        "overtime_goals": _num(raw.get("otGoals")),
        "shots": _num(raw.get("shots")),
        "shooting_pct": _pct(raw.get("shootingPct")),
        "even_strength_goals": _num(raw.get("evGoals")),
        "even_strength_points": _num(raw.get("evPoints")),
        "points_per_game": round(_num(raw.get("pointsPerGame")), 2),
        "toi_per_game": round(_num(raw.get("timeOnIcePerGame")) / 60, 1) if raw.get("timeOnIcePerGame") else 0,
        "faceoff_win_pct": _pct(raw.get("faceoffWinPct")),
    }
    # Only write a stat the row actually carries: if the NHL renames a field the
    # stored value is kept, never overwritten with a made-up 0.
    if realtime is not None:
        if "hits" in realtime:
            out["hits"] = _num(realtime.get("hits"))
        if "blockedShots" in realtime:
            out["blocked_shots"] = _num(realtime.get("blockedShots"))
    if faceoffs is not None and "totalFaceoffWins" in faceoffs:
        out["faceoffs_won"] = int(_num(faceoffs["totalFaceoffWins"]))
    return out


def goalie_stats_from_raw(raw: dict) -> dict:
    ot = _num(raw.get("otLosses"))
    return {
        "games_played": _num(raw.get("gamesPlayed")),
        "games_started": _num(raw.get("gamesStarted")),
        "goals": _num(raw.get("goals")),
        "assists": _num(raw.get("assists")),
        "points": _num(raw.get("points")),
        "penalty_minutes": _num(raw.get("penaltyMinutes")),
        "wins": _num(raw.get("wins")),
        "losses": _num(raw.get("losses")),
        "overtime_losses": ot,       # the name scoring and conditions use
        "ot_losses": ot,             # the name the seed used; kept so nothing reading it breaks
        "saves": _num(raw.get("saves")),
        "save_pct": _pct(raw.get("savePct")),
        "goals_against_avg": round(_num(raw.get("goalsAgainstAverage")), 2),
        "goals_against": _num(raw.get("goalsAgainst")),
        "shots_against": _num(raw.get("shotsAgainst")),
        "shutouts": _num(raw.get("shutouts")),
        "toi_total": round(_num(raw.get("timeOnIce")) / 60, 1) if raw.get("timeOnIce") else 0,
    }


# ── Fetching (blocking; run in a thread) ─────────────────────────────────────
def _fetch_skater_report(client, season_id: str, report_type: str, batch_size: int = 100) -> list:
    from nhlpy.api.query.builder import QueryBuilder
    from nhlpy.api.query.filters.season import SeasonQuery
    from nhlpy.api.query.filters.game_type import GameTypeQuery

    ctx = QueryBuilder().build(filters=[
        SeasonQuery(season_start=season_id, season_end=season_id),
        GameTypeQuery(game_type="2"),
    ])
    rows, start = [], 0
    while True:
        res = client.stats.skater_stats_with_query_context(
            report_type=report_type, query_context=ctx, aggregate=True, start=start, limit=batch_size)
        data = res.get("data", [])
        if not data:
            break
        rows.extend(data)
        start += batch_size
        if len(rows) >= res.get("total", 0):
            break
    return rows


def _fetch_goalies(client, season_id: str, batch_size: int = 100) -> list:
    rows, start = [], 0
    while True:
        data = client.stats.goalie_stats_summary(
            start_season=season_id, end_season=season_id, aggregate=True, start=start, limit=batch_size)
        if not data:
            break
        rows.extend(data)
        start += batch_size
        if len(data) < batch_size:
            break
    return rows


def fetch_official_rows(season_id: str, client=None) -> Dict[str, Any]:
    """Season rows from the NHL stats API. The extra skater reports are best
    effort: if one fails its fields are simply not updated this run."""
    if client is None:
        from nhlpy.nhl_client import NHLClient
        client = NHLClient()
    skaters = _fetch_skater_report(client, season_id, "summary")
    goalies = _fetch_goalies(client, season_id)
    realtime = faceoffs = None
    try:
        realtime = {r["playerId"]: r for r in _fetch_skater_report(client, season_id, "realtime")}
    except Exception as e:
        logger.warning("realtime report failed (hits/blocks not updated): %s", e)
    try:
        faceoffs = {r["playerId"]: r for r in _fetch_skater_report(client, season_id, "faceoffwins")}
    except Exception as e:
        logger.warning("faceoffwins report failed (faceoffs not updated): %s", e)
    return {"skaters": skaters, "goalies": goalies, "realtime": realtime, "faceoffs": faceoffs}


# Fields read from the extra skater reports. If none of a report's rows carries
# one, the NHL has probably renamed it; the refresh summary says which.
EXPECTED_REPORT_FIELDS = {
    "realtime": ("hits", "blockedShots"),
    "faceoffwins": ("totalFaceoffWins",),
}


def missing_report_fields(rows: Dict[str, Any]) -> list:
    """Expected report fields that no row carries (empty when all look right)."""
    missing = []
    rt = rows.get("realtime")
    if rt:
        for f in EXPECTED_REPORT_FIELDS["realtime"]:
            if not any(f in r for r in rt.values()):
                missing.append(f"realtime.{f}")
    fo = rows.get("faceoffs")
    if fo:
        for f in EXPECTED_REPORT_FIELDS["faceoffwins"]:
            if not any(f in r for r in fo.values()):
                missing.append(f"faceoffwins.{f}")
    return missing


# ── Writing ──────────────────────────────────────────────────────────────────
def build_updates(rows: Dict[str, Any]) -> Dict[int, dict]:
    """nhl_id -> stat fields, from the rows `fetch_official_rows` returns."""
    out: Dict[int, dict] = {}
    for r in rows.get("skaters") or []:
        pid = r.get("playerId")
        if pid:
            out[int(pid)] = skater_stats_from_raw(
                r,
                (rows.get("realtime") or {}).get(pid) if rows.get("realtime") is not None else None,
                (rows.get("faceoffs") or {}).get(pid) if rows.get("faceoffs") is not None else None,
            )
    for r in rows.get("goalies") or []:
        pid = r.get("playerId")
        if pid:
            out[int(pid)] = goalie_stats_from_raw(r)
    return out


def _season_row(player: dict, stats: dict, short: str, now) -> dict:
    """The player_season_stats shape the iter182 backfill and the player lists read."""
    return {
        "player_id": str(player["_id"]), "nhl_id": player.get("nhl_id"),
        "season": short, "season_type": "regular",
        "games_played": stats.get("games_played", 0),
        "goals": stats.get("goals", 0), "assists": stats.get("assists", 0), "points": stats.get("points", 0),
        "plus_minus": stats.get("plus_minus", 0), "sog": stats.get("shots", 0),
        "ppg": stats.get("power_play_goals", 0), "shg": stats.get("short_handed_goals", 0),
        "hits": stats.get("hits", 0), "blocks": stats.get("blocked_shots", 0),
        "wins": stats.get("wins", 0), "losses": stats.get("losses", 0), "saves": stats.get("saves", 0),
        "goals_against": stats.get("goals_against", 0), "shutouts": stats.get("shutouts", 0),
        "synced_at": now,
    }


async def _archive_previous_season(db, new_label: str, now) -> int:
    """When the season turns over, keep last season's totals in
    player_season_stats before they are replaced. Returns rows archived."""
    archived = 0
    async for p in db.players.find({"season": {"$exists": True, "$nin": [new_label, None]}, "games_played": {"$gt": 0}}):
        short = short_label(p.get("season"))
        if not short:
            continue
        stats = {k: p.get(k, 0) for k in set(SKATER_STAT_FIELDS) | set(GOALIE_STAT_FIELDS)}
        await db.player_season_stats.update_one(
            {"player_id": str(p["_id"]), "season": short, "season_type": "regular"},
            {"$setOnInsert": _season_row(p, stats, short, now)}, upsert=True)
        archived += 1
    return archived


async def _reset_unlisted(db, season: Dict[str, str], now) -> int:
    """New season: a player this job wrote last season who has no row yet this
    season has played no games, so their totals are zero, not last season's.
    Only rows this job stamped are touched; seed-only and prospect rows are not."""
    stale = {"stats_source": "nhl_official", "season": {"$nin": [season["label"], None]}}
    skaters = {**stale, "player_type": {"$ne": "goalie"}, "position": {"$ne": "G"}}
    goalies = {**stale, "$or": [{"player_type": "goalie"}, {"position": "G"}]}
    stamp = {"season": season["label"], "stats_season_id": season["id"], "stats_updated_at": now}
    n = 0
    for query, fields in ((skaters, SKATER_STAT_FIELDS), (goalies, GOALIE_STAT_FIELDS)):
        res = await db.players.update_many(query, {"$set": {**{f: 0 for f in fields}, **stamp}})
        n += res.modified_count
    return n


async def refresh_official_totals(
    db,
    *,
    season: Optional[Dict[str, str]] = None,
    fetcher: Optional[Callable[[str], Dict[str, Any]]] = None,
    min_fraction: float = 0.25,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Pull official season totals and write them onto existing players.

    Refuses to write when the NHL returns far fewer rows than we have players
    (an outage or a bad response must never zero the league). Players the NHL
    returns that we don't have are counted, not created: new players arrive
    through the roster sync.
    """
    season = season or season_for()
    now = now or datetime.now(timezone.utc)
    fetch = fetcher or fetch_official_rows
    try:
        rows = await asyncio.to_thread(fetch, season["id"])
    except Exception as e:
        logger.warning("season totals fetch failed: %s", e)
        return await _record(db, {"ok": False, "error": f"fetch failed: {e}", "season": season["label"]}, now)

    updates = build_updates(rows)
    have = await db.players.count_documents({"nhl_id": {"$exists": True}})
    if not updates or len(updates) < have * min_fraction:
        msg = f"NHL returned {len(updates)} rows for {have} players; not writing"
        logger.warning(msg)
        return await _record(db, {"ok": False, "error": msg, "season": season["label"], "rows": len(updates)}, now)

    archived = await _archive_previous_season(db, season["label"], now)

    ops, season_ops, matched_ids = [], [], set()
    async for p in db.players.find({"nhl_id": {"$in": list(updates)}}, {"nhl_id": 1}):
        matched_ids.add(p["nhl_id"])
        stats = updates[p["nhl_id"]]
        ops.append(UpdateOne({"_id": p["_id"]}, {"$set": {
            **stats, "season": season["label"], "stats_season_id": season["id"],
            "stats_updated_at": now, "stats_source": "nhl_official",
        }}))
        season_ops.append(UpdateOne(
            {"player_id": str(p["_id"]), "season": season["short"], "season_type": "regular"},
            {"$set": _season_row(p, stats, season["short"], now)}, upsert=True))
    if ops:
        await db.players.bulk_write(ops, ordered=False)
        await db.player_season_stats.bulk_write(season_ops, ordered=False)
    reset = await _reset_unlisted(db, season, now)

    summary = {
        "ok": True, "season": season["label"], "rows": len(updates), "updated": len(ops),
        "not_in_our_players": len(updates) - len(matched_ids), "archived_previous_season": archived,
        "reset_to_zero": reset,
        "hits_and_blocks": rows.get("realtime") is not None, "faceoffs": rows.get("faceoffs") is not None,
        "missing_fields": missing_report_fields(rows),
    }
    if summary["missing_fields"]:
        logger.warning("NHL report fields not found (renamed?): %s", summary["missing_fields"])
    logger.info("Season totals refreshed: %s", summary)
    return await _record(db, summary, now)


async def _record(db, summary: dict, now) -> dict:
    summary = {**summary, "ran_at": now.isoformat()}
    await db.system_state.update_one({"_id": "season_totals"}, {"$set": {"latest": summary, "updated_at": now}}, upsert=True)
    return summary


async def season_totals_loop(db, interval_sec: int = DEFAULT_INTERVAL_SEC, first_delay: int = 20):
    """Refresh every few hours. Totals only change when games finish, so more
    often than this buys nothing."""
    from services import worker_lease

    logger.info("Season totals worker started (interval=%ss)", interval_sec)
    await asyncio.sleep(first_delay)
    while True:
        try:
            # One replica at a time, and not again within the interval.
            async with worker_lease.held(db, "season_totals", ttl_sec=15 * 60, min_gap_sec=interval_sec * 0.8) as ok:
                if ok:
                    await refresh_official_totals(db)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # keep the loop alive
            logger.exception("season totals loop error: %s", e)
        await asyncio.sleep(interval_sec)
