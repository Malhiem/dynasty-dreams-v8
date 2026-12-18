"""Lineup efficiency: how much of the best possible lineup a manager actually started.

For each day a team's players had games, compare

* actual  - fantasy points from the players who were in an active slot (the same rule that scores matchups:
            owned at puck drop, and active in `lineup_status_periods`), with
* optimal - the best lineup that day could have fielded from every player the team owned who played.

efficiency = actual / optimal over the period. It ignores how good the players were, so it measures lineup
decisions only. It needs no opponent, so it works the same for private leagues and across leagues.

The slot template matches the default starting slots (2 C, LW, RW, a W flex, 2 D, a UTIL) plus goalie slots
(`league.goalie_slots`, default 2). Position groups are nested, so filling the dedicated slots with the best of
each position, then the W flex, then UTIL, is optimal.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from bson import ObjectId

from utils.scoring_roster import ACTIVE_SECTIONS

DEFAULT_GOALIE_SLOTS = 2
DEDICATED = (("C", 2), ("LW", 1), ("RW", 1), ("D", 2))
WINGS = ("LW", "RW", "W")


def best_lineup_points(day_players: list[dict], goalie_slots: int = DEFAULT_GOALIE_SLOTS) -> float:
    """Best total from {"position", "fpts"} rows using the slot template above."""
    pool: dict[str, list[float]] = {}
    for p in day_players:
        pool.setdefault(p["position"] if p["position"] in ("C", "LW", "RW", "D", "G", "W") else "UTIL", []).append(float(p["fpts"]))
    for v in pool.values():
        v.sort(reverse=True)
    total = 0.0
    total += sum(pool.get("G", [])[:max(0, goalie_slots)])
    for pos, n in DEDICATED:
        total += sum(pool.get(pos, [])[:n])
        pool[pos] = pool.get(pos, [])[n:]
    # the W flex takes the best remaining winger; UTIL then takes the best remaining skater of any position
    wingers = sorted((x, pos) for pos in WINGS for x in pool.get(pos, []))
    if wingers:
        best, pos = wingers[-1]
        total += best
        pool[pos].remove(best)
    rest = [x for pos in ("C", "LW", "RW", "W", "D", "UTIL") for x in pool.get(pos, [])]
    if rest:
        total += max(rest)
    return round(total, 2)


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _owned_at(spans: list, at: datetime) -> bool:
    return any(_utc(a) <= at and (r is None or _utc(r) > at) for a, r in spans)


def _active_at(periods: list, at: datetime) -> bool:
    """Same rule as daily scoring: no tracking -> active; tracking but no period covering the game -> not active."""
    if not periods:
        return True
    for p in periods:
        s, e = _utc(p.get("started_at")), _utc(p.get("ended_at"))
        if s and s <= at and (e is None or e > at):
            return p.get("position", "bench") in ACTIVE_SECTIONS
    return False


async def team_lineup_efficiency(db, league: dict, team_id: str, start: date, end: date) -> dict:
    from live_scoring_worker import _fantasy_points_from_live  # noqa: F401  (keeps import side effects identical to scoring)
    from utils.game_allocation import _build_game_date_map, _parse_game_date, calc_game_fpts_from_live

    league_id = str(league["_id"])
    lo = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
    hi = datetime.combine(end, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=1)
    spans: dict[str, list] = {}
    async for d in db.player_ownership_periods.find(
        {"team_id": team_id, "league_id": league_id, "acquired_at": {"$lt": hi},
         "$or": [{"released_at": None}, {"released_at": {"$gt": lo}}]},
        {"player_id": 1, "acquired_at": 1, "released_at": 1},
    ):
        spans.setdefault(d["player_id"], []).append((d["acquired_at"], d.get("released_at")))
    if not spans:
        return _summary({}, start, end)
    periods: dict[str, list] = {}
    async for p in db.lineup_status_periods.find({"team_id": team_id, "league_id": league_id, "player_id": {"$in": list(spans)}}):
        periods.setdefault(p["player_id"], []).append(p)
    players = await db.players.find(
        {"_id": {"$in": [ObjectId(x) for x in spans]}},
        {"position": 1, "player_type": 1, "live_stats": 1},
    ).to_list(300)
    game_ids = []
    for pl in players:
        for gid in (pl.get("live_stats") or {}):
            try:
                game_ids.append(int(gid))
            except (TypeError, ValueError):
                pass
    starts = await _build_game_date_map(db, game_ids)
    config = await db.scoring_configs.find_one({"league_id": league_id})

    days: dict[str, dict] = {}
    for pl in players:
        pid = str(pl["_id"])
        goalie = pl.get("player_type") == "goalie" or pl.get("position") == "G"
        for gid, ls in (pl.get("live_stats") or {}).items():
            try:
                at = starts.get(int(gid))
            except (TypeError, ValueError):
                at = None
            at = _utc(at or _parse_game_date(ls.get("updated_at")))
            if at is None or not (lo <= at < hi) or not _owned_at(spans.get(pid, []), at):
                continue
            row = days.setdefault(at.date().isoformat(), {"actual": 0.0, "pool": []})
            fpts = calc_game_fpts_from_live(ls, goalie, config)
            row["pool"].append({"position": "G" if goalie else pl.get("position"), "fpts": fpts})
            if _active_at(periods.get(pid, []), at):
                row["actual"] += fpts
    goalie_slots = int(league.get("goalie_slots") or DEFAULT_GOALIE_SLOTS)
    for row in days.values():
        row["optimal"] = best_lineup_points(row["pool"], goalie_slots)
        row["actual"] = round(min(row["actual"], row["optimal"]), 2)
    return _summary(days, start, end)


def _summary(days: dict, start: date, end: date) -> dict:
    actual = round(sum(d["actual"] for d in days.values()), 2)
    optimal = round(sum(d["optimal"] for d in days.values()), 2)
    return {
        "start": start.isoformat(), "end": end.isoformat(),
        "actual": actual, "optimal": optimal, "left_on_bench": round(optimal - actual, 2),
        "efficiency": round(actual / optimal, 4) if optimal > 0 else None,
        "days_scored": len(days),
    }
