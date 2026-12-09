"""Manager skill cache, percentiles and badges.

`manager_skill` holds one document per team (`_id` = team id) with its season lineup efficiency and waiver value,
refreshed nightly (and on demand when a team has none or a stale one). Percentiles compare a team or user with
every *qualifying* team: a league that counts (not opted out, not a sandbox) with at least MIN_TEAMS_FOR_TIERS
teams, and enough sample (MIN_DAYS_FOR_SCORE scored game days; MIN_ADDS_FOR_WAIVER adds; MIN_PICKS_FOR_DRAFT resolved
picks; MIN_TRADES_FOR_TRADE resolved trades).
"""
from __future__ import annotations

import logging
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from routes.ratings import MIN_TEAMS_FOR_TIERS, league_is_rated
from services.draft_value import league_draft_values
from services.lineup_efficiency import team_lineup_efficiency
from services.trade_value import league_trade_values
from services.waiver_value import team_waiver_value

logger = logging.getLogger("manager_skill")

MIN_DAYS_FOR_SCORE = 10
MIN_ADDS_FOR_WAIVER = 3
MIN_PICKS_FOR_DRAFT = 5
MIN_TRADES_FOR_TRADE = 3
MAX_AGE = timedelta(hours=26)
# (cutoff percentile of the pool, label). A badge shows the best level a manager has reached.
BADGE_LEVELS = ((99, "Top 1%"), (95, "Top 5%"), (90, "Top 10%"), (75, "Top 25%"))
BADGE_NAMES = {"lineup": "Lineup Genius", "waiver": "Waiver Wizard", "draft": "Draft Savant", "trade": "Trade Shark"}

_pools: dict = {"at": None, "lineup": [], "waiver": [], "draft": [], "trade": []}

EMPTY_DRAFT = {"picks": 0, "value": 0.0, "pending": 0, "best": [], "worst": []}
EMPTY_TRADE = {"trades": 0, "value": 0.0, "pending": 0, "best": [], "worst": []}


def season_range(league: dict) -> tuple[date, date]:
    try:
        start = date.fromisoformat(str(league.get("season_start_date")).split("T")[0])
    except (TypeError, ValueError):
        start = date(2025, 10, 7)
    return start, datetime.now(timezone.utc).date()


def percentile_of(value: float, pool: list[float]) -> Optional[float]:
    """Percent of the pool this value beats, counting ties as half (None for an empty pool)."""
    if not pool:
        return None
    below, upto = bisect_left(pool, value), bisect_right(pool, value)
    return round(100.0 * (below + (upto - below) / 2) / len(pool), 1)


def badge_for(kind: str, pct: Optional[float]) -> Optional[dict]:
    if pct is None:
        return None
    for cutoff, label in BADGE_LEVELS:
        if pct >= cutoff:
            return {"key": kind, "name": BADGE_NAMES[kind], "level": label, "percentile": pct}
    return None


async def league_context(db, league: dict) -> dict:
    """League-wide results (drafts and trades are scored across the whole league), computed once per refresh."""
    return {"draft": await league_draft_values(db, league), "trade": await league_trade_values(db, league)}


async def compute_team(db, league: dict, team: dict, ctx: Optional[dict] = None) -> dict:
    start, end = season_range(league)
    team_id = str(team["_id"])
    ctx = ctx or await league_context(db, league)
    lineup = await team_lineup_efficiency(db, league, team_id, start, end)
    waiver = await team_waiver_value(db, league, team_id, start, end)
    teams_in_league = await db.teams.count_documents({"league_id": str(league["_id"])})
    doc = {
        "league_id": str(league["_id"]), "owner_id": team.get("owner_id"), "team_name": team.get("name"),
        "lineup": lineup, "waiver": waiver,
        "draft": ctx["draft"].get(team_id, EMPTY_DRAFT), "trade": ctx["trade"].get(team_id, EMPTY_TRADE),
        "qualifying": league_is_rated(league) and teams_in_league >= MIN_TEAMS_FOR_TIERS,
        "computed_at": datetime.now(timezone.utc),
    }
    await db.manager_skill.replace_one({"_id": team_id}, {"_id": team_id, **doc}, upsert=True)
    return doc


async def team_skill(db, league: dict, team: dict, force: bool = False) -> dict:
    """Cached skill for a team; recomputed when missing, stale (over MAX_AGE) or forced."""
    cached = await db.manager_skill.find_one({"_id": str(team["_id"])})
    if cached and not force:
        at = cached.get("computed_at")
        if at is not None and datetime.now(timezone.utc) - (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) < MAX_AGE:
            return cached
    return await compute_team(db, league, team)


async def load_pools(db) -> dict:
    """Sorted team values from qualifying, sufficiently-sampled teams (60s in-memory cache)."""
    now = datetime.now(timezone.utc)
    if _pools["at"] and (now - _pools["at"]).total_seconds() < 60:
        return _pools
    lineup, waiver, draft, trade = [], [], [], []
    async for d in db.manager_skill.find({"qualifying": True}, {"lineup": 1, "waiver": 1, "draft": 1, "trade": 1}):
        eff = (d.get("lineup") or {}).get("efficiency")
        if eff is not None and (d["lineup"].get("days_scored") or 0) >= MIN_DAYS_FOR_SCORE:
            lineup.append(float(eff))
        if (d.get("waiver") or {}).get("adds", 0) >= MIN_ADDS_FOR_WAIVER:
            waiver.append(float(d["waiver"]["value"]))
        if (d.get("draft") or {}).get("picks", 0) >= MIN_PICKS_FOR_DRAFT:
            draft.append(float(d["draft"]["value"]))
        if (d.get("trade") or {}).get("trades", 0) >= MIN_TRADES_FOR_TRADE:
            trade.append(float(d["trade"]["value"]))
    _pools.update({"at": now, "lineup": sorted(lineup), "waiver": sorted(waiver), "draft": sorted(draft), "trade": sorted(trade)})
    return _pools


async def refresh_all(db) -> dict:
    """Recompute every team in leagues that count. Run nightly."""
    counts = {"teams": 0, "errors": 0}
    async for league in db.leagues.find({"elo_enabled": {"$ne": False}, "is_test_sandbox": {"$ne": True}}):
        try:
            ctx = await league_context(db, league)
        except Exception as exc:
            counts["errors"] += 1
            logger.warning("manager_skill league %s failed: %s", league.get("_id"), exc)
            continue
        async for team in db.teams.find({"league_id": str(league["_id"])}):
            try:
                await compute_team(db, league, team, ctx)
                counts["teams"] += 1
            except Exception as exc:  # one bad team must not stop the run
                counts["errors"] += 1
                logger.warning("manager_skill team %s failed: %s", team.get("_id"), exc)
    _pools["at"] = None
    return counts


async def manager_skill_loop(db, interval_seconds: int = 24 * 3600):
    import asyncio
    from services import worker_lease
    while True:
        try:
            async with worker_lease.held(db, "manager_skill", ttl_sec=3600, min_gap_sec=interval_seconds * 0.9) as ok:
                if ok:
                    logger.info("manager_skill refreshed: %s", await refresh_all(db))
        except Exception as exc:
            logger.error("manager_skill loop error: %s", exc)
        await asyncio.sleep(interval_seconds)
