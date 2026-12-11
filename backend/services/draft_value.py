"""Draft value: how a manager's picks turned out against where they were taken.

For one completed draft, every drafted player gets a production total: his fantasy points (this league's scoring) in
the sport's futures horizon after he was picked (hockey: four years, the same horizon trades use). The "slot equivalent" of overall pick k is the k-th best total in that
same draft, so no outside rankings are needed and league size and scoring are normalised automatically.

  pick value = production of the player taken - slot equivalent of that pick, capped at +/-PICK_CAP.

The team that made the pick gets the credit (the one on the clock, whoever held it originally), and the sum over a
draft is zero. A draft is scored only once its window has passed; before that its picks are "pending". Drafts are zero-sum within each league, so a team's total says how much it beat its own draft room.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services.lineup_efficiency import _utc
from services.player_points import load_games, points_between
from services.trade_value import horizon_days

PICK_CAP = 150.0


def slot_values(totals: list[float]) -> list[float]:
    """Slot equivalents: the k-th best total sits at index k-1 (overall pick k)."""
    return sorted(totals, reverse=True)


def pick_value(points: float, slot_equivalent: float, cap: float = PICK_CAP) -> float:
    return round(max(-cap, min(cap, points - slot_equivalent)), 2)


def _when(pick: dict):
    try:
        return _utc(datetime.fromisoformat(str(pick.get("timestamp")).replace("Z", "+00:00")))
    except ValueError:
        return None


async def league_draft_values(db, league: dict) -> dict[str, dict]:
    """{team_id: {"picks", "value", "pending", "best", "worst"}} over the league's drafts."""
    league_id = str(league["_id"])
    now = datetime.now(timezone.utc)
    window = timedelta(days=horizon_days(True, league.get("sport", "nhl")))
    teams: dict[str, dict] = {}
    async for draft in db.drafts.find({"league_id": league_id, "status": "completed"}):
        picks = [p for p in (draft.get("picks") or []) if p.get("player_id") and p.get("team_id") and _when(p)]
        if not picks:
            continue
        done = max(_when(p) for p in picks)
        games = await load_games(db, league_id, [p["player_id"] for p in picks])
        resolved = now >= done + window
        names = {p["player_id"]: (p.get("player") or {}).get("name") for p in picks}
        totals = {p["overall"]: points_between(games[p["player_id"]], _when(p), _when(p) + window) for p in picks}
        slots = slot_values(list(totals.values()))
        for rank, p in enumerate(sorted(picks, key=lambda x: x["overall"])):
            t = teams.setdefault(p["team_id"], {"picks": 0, "value": 0.0, "pending": 0, "rows": []})
            if not resolved:
                t["pending"] += 1
                continue
            v = pick_value(totals[p["overall"]], slots[rank])
            t["picks"] += 1
            t["value"] = round(t["value"] + v, 2)
            t["rows"].append({"overall": p["overall"], "name": names.get(p["player_id"]), "value": v})
    for t in teams.values():
        rows = sorted(t.pop("rows"), key=lambda r: -r["value"])
        t["best"], t["worst"] = rows[:3], [r for r in rows[::-1][:3] if r["value"] < 0]
    return teams
