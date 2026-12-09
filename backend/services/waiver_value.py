"""Waiver value: what a manager's free-agent and waiver adds produced, net of who they gave up.

For each add (an ownership span opened by source "add" or "waiver"), over the window from the add until the added
player left the team (or the period ended):

  produced = fantasy points the added player scored in games while he was in an active lineup slot
  given_up = fantasy points the player dropped in the same transaction scored in that window (all his games;
             he is what the manager chose not to keep). No drop -> 0 (an open roster spot).
  value    = produced - given_up, capped at +/-ADD_CAP so one breakout or one bust cannot decide a season.

A benched add earns nothing, a bad swap is negative, and churn is neutral in expectation, so adding more players
is not rewarded for its own sake. Needs no opponent, so it compares across leagues and private leagues.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from bson import ObjectId

from services.lineup_efficiency import _active_at, _utc

ADD_CAP = 100.0
PAIR_SECONDS = 120                  # a drop within this long of an add on the same team is the same transaction
ADD_SOURCES = ("add", "waiver")
NOT_A_DROP = ("trade", "admin")


def add_value(produced: float, given_up: float, cap: float = ADD_CAP) -> float:
    return round(max(-cap, min(cap, produced - given_up)), 2)


def pair_drop(add: dict, releases: list[dict]):
    """The span released within PAIR_SECONDS of this add (same team, not a trade/admin move), nearest first."""
    t = _utc(add["acquired_at"])
    best = None
    for r in releases:
        if r["player_id"] == add["player_id"] or r.get("release_source") in NOT_A_DROP:
            continue
        gap = abs((_utc(r["released_at"]) - t).total_seconds())
        if gap <= PAIR_SECONDS and (best is None or gap < best[0]):
            best = (gap, r)
    return best[1] if best else None


async def team_waiver_value(db, league: dict, team_id: str, start: date, end: date) -> dict:
    from utils.game_allocation import _build_game_date_map, _parse_game_date, calc_game_fpts_from_live

    league_id = str(league["_id"])
    lo = datetime.combine(start, datetime.min.time(), tzinfo=timezone.utc)
    hi = datetime.combine(end, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=1)
    spans = await db.player_ownership_periods.find(
        {"team_id": team_id, "league_id": league_id, "acquired_at": {"$lt": hi},
         "$or": [{"released_at": None}, {"released_at": {"$gt": lo}}]},
    ).to_list(2000)
    adds = [s for s in spans if s.get("source") in ADD_SOURCES and _utc(s["acquired_at"]) >= lo]
    if not adds:
        return _summary([])
    releases = [s for s in spans if s.get("released_at")]
    pairs = [(a, pair_drop(a, releases)) for a in adds]
    ids = {a["player_id"] for a, _ in pairs} | {d["player_id"] for _, d in pairs if d}
    lineup: dict[str, list] = {}
    async for p in db.lineup_status_periods.find({"team_id": team_id, "league_id": league_id, "player_id": {"$in": list(ids)}}):
        lineup.setdefault(p["player_id"], []).append(p)
    players = {str(p["_id"]): p for p in await db.players.find(
        {"_id": {"$in": [ObjectId(i) for i in ids]}}, {"name": 1, "position": 1, "player_type": 1, "live_stats": 1}).to_list(2000)}
    game_ids = []
    for p in players.values():
        for gid in (p.get("live_stats") or {}):
            try:
                game_ids.append(int(gid))
            except (TypeError, ValueError):
                pass
    starts = await _build_game_date_map(db, game_ids)
    config = await db.scoring_configs.find_one({"league_id": league_id})

    def games(pid: str):
        p = players.get(pid) or {}
        goalie = p.get("player_type") == "goalie" or p.get("position") == "G"
        for gid, ls in (p.get("live_stats") or {}).items():
            try:
                at = starts.get(int(gid))
            except (TypeError, ValueError):
                at = None
            at = _utc(at or _parse_game_date(ls.get("updated_at")))
            if at is not None:
                yield at, calc_game_fpts_from_live(ls, goalie, config)

    now = datetime.now(timezone.utc)
    rows = []
    for add, drop in pairs:
        t0 = _utc(add["acquired_at"])
        t1 = min(_utc(add.get("released_at")) or now, hi)
        produced = sum(f for at, f in games(add["player_id"]) if t0 <= at < t1 and _active_at(lineup.get(add["player_id"], []), at))
        given_up = sum(f for at, f in games(drop["player_id"]) if t0 <= at < t1) if drop else 0.0
        rows.append({"player_id": add["player_id"], "name": (players.get(add["player_id"]) or {}).get("name"),
                     "dropped": (players.get(drop["player_id"]) or {}).get("name") if drop else None,
                     "produced": round(produced, 2), "given_up": round(given_up, 2),
                     "value": add_value(produced, given_up)})
    return _summary(rows)


def _summary(rows: list[dict]) -> dict:
    ranked = sorted(rows, key=lambda r: -r["value"])
    return {"adds": len(rows), "value": round(sum(r["value"] for r in rows), 2),
            "best": ranked[:3], "worst": [r for r in ranked[::-1][:3] if r["value"] < 0]}
