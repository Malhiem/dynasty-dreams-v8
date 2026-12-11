"""Trade value: what each side's incoming assets produced for it over a fixed horizon, counting futures.

For an executed two-team trade, side A's value is   production of what A received  -  production of what B received,
which is zero-sum, so one side's gain is the other's loss.

* A player counts for the points he scores while he is on the receiving team AND in an active lineup slot, from the
  trade until he leaves that team or the horizon ends.
* A draft pick counts as the player it became: when the pick is used in a draft, that player's production from the
  pick onward counts for the team that made the pick. A pick the receiver traded on before using it counts 0 here (it
  is part of its own later trade). A prospect counts like any player: nothing until he plays.

Futures take time, so a trade is PENDING (no verdict, no percentile, no badge) until

  * the horizon has passed - the sport's futures horizon if either side received a pick or a prospect (hockey: four
    years, since picks and prospects take that long to become NHL players), its veterans horizon (one season) if it
    was veterans only, AND
  * every pick in it has been used in a draft.

Value per trade is capped at +/-TRADE_CAP. A star-for-futures trade therefore reads as pending while the picks are
unspent, then resolves on the production the futures actually delivered against the star's. Multi-team trades are
not scored.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bson import ObjectId

from services.lineup_efficiency import _active_at, _utc
from services.player_points import load_games, points_between

# Days until a trade is judged, by sport: (involving picks or prospects, veterans only). Unlisted sports use DEFAULT_HORIZONS.
HORIZONS = {"nhl": (4 * 365, 365), "hockey": (4 * 365, 365)}
DEFAULT_HORIZONS = (2 * 365, 365)
TRADE_CAP = 150.0
SPAN_SLACK = timedelta(days=1)       # the ownership log and the trade stamp their own "now"


def trade_value(received: float, given: float, cap: float = TRADE_CAP) -> float:
    return round(max(-cap, min(cap, received - given)), 2)


def horizon_days(has_futures: bool, sport: str = "nhl") -> int:
    futures, veterans = HORIZONS.get((sport or "nhl").lower(), DEFAULT_HORIZONS)
    return futures if has_futures else veterans


def _assets(trade: dict, key_a: str, key_b: str) -> list[dict]:
    return [{**a, "kind": a.get("asset_type") or a.get("type")} for a in (trade.get(key_a) or trade.get(key_b) or [])]


def _sides(trade: dict):
    """(proposer team, assets the proposer gave, target team, assets the target gave) for either trade flow."""
    if trade.get("proposer_team_id") and trade.get("target_team_id"):
        return (trade["proposer_team_id"], _assets(trade, "assets_offered", "proposer_assets"),
                trade["target_team_id"], _assets(trade, "assets_requested", "receiver_assets"))
    if trade.get("proposer_team_id") and trade.get("receiver_team_id"):
        return (trade["proposer_team_id"], _assets(trade, "proposer_assets", "assets_offered"),
                trade["receiver_team_id"], _assets(trade, "receiver_assets", "assets_requested"))
    return None


def _when(trade: dict):
    for key in ("executed_at", "processed_at"):
        raw = trade.get(key)
        if isinstance(raw, datetime):
            return _utc(raw)
        if raw:
            try:
                return _utc(datetime.fromisoformat(str(raw).replace("Z", "+00:00")))
            except ValueError:
                pass
    return None


class _Ctx:
    """Lookups shared by every trade in a league, so each table is read once."""

    async def load(self, db, league_id: str):
        self.db, self.league_id = db, league_id
        self.picks = {str(p["_id"]): p async for p in db.draft_picks.find({"league_id": league_id})}
        self.made: dict[tuple, dict] = {}
        async for d in db.drafts.find({"league_id": league_id}, {"picks": 1}):
            for p in d.get("picks") or []:
                self.made[(str(d["_id"]), p.get("overall"))] = p
        self.spans: dict[tuple, list] = {}
        async for s in db.player_ownership_periods.find({"league_id": league_id}):
            self.spans.setdefault((s["team_id"], s["player_id"]), []).append(s)
        self.lineup: dict[tuple, list] = {}
        async for s in db.lineup_status_periods.find({"league_id": league_id}):
            self.lineup.setdefault((s["team_id"], s["player_id"]), []).append(s)
        self.prospects = {str(p["_id"]) for p in await db.players.find({"player_type": "prospect"}, {"_id": 1}).to_list(100000)}
        return self

    def pick_outcome(self, asset: dict):
        """('unused',) | ('used', team_id, player_id, picked_at)  |  None when the pick row cannot be found."""
        row = self.picks.get(str(asset.get("pick_id") or ""))
        if not row:
            return None
        made = self.made.get((str(row.get("draft_id")), row.get("overall")))
        if not made or not made.get("player_id"):
            return ("unused",)
        return ("used", made["team_id"], made["player_id"], _when({"executed_at": made.get("timestamp")}))


def _production(ctx: _Ctx, games: dict, team_id: str, player_id: str, since: datetime, horizon_end: datetime, now: datetime) -> float:
    spans = [s for s in ctx.spans.get((team_id, player_id), []) if _utc(s["acquired_at"]) >= since - SPAN_SLACK]
    if not spans:
        return 0.0
    span = min(spans, key=lambda s: _utc(s["acquired_at"]))
    t0 = max(_utc(span["acquired_at"]), since - SPAN_SLACK)
    t1 = min(_utc(span.get("released_at")) or now, horizon_end)
    lineup = ctx.lineup.get((team_id, player_id), [])
    return points_between(games.get(player_id, []), t0, t1, lambda at: _active_at(lineup, at))


async def league_trade_values(db, league: dict) -> dict[str, dict]:
    """{team_id: {"trades", "value", "pending", "best", "worst"}} for the league's executed two-team trades."""
    league_id = str(league["_id"])
    now = datetime.now(timezone.utc)
    ctx = await _Ctx().load(db, league_id)
    trades = await db.trades.find({"league_id": league_id, "status": "executed"}).to_list(5000)
    needed: set[str] = set()
    plan = []
    for tr in trades:
        sides, when = _sides(tr), _when(tr)
        if not sides or not when:
            continue
        a_team, a_gave, b_team, b_gave = sides
        legs = {}
        futures = False
        pending = False
        for team, gets in ((a_team, b_gave), (b_team, a_gave)):
            players = []
            for asset in gets:
                if asset["kind"] == "player" and asset.get("player_id"):
                    players.append((asset["player_id"], when))
                    futures = futures or asset["player_id"] in ctx.prospects
                    needed.add(asset["player_id"])
                elif asset["kind"] == "pick":
                    futures = True
                    out = ctx.pick_outcome(asset)
                    if out is None or out[0] == "unused":
                        pending = pending or out is not None
                    elif out[1] == team and out[3]:
                        players.append((out[2], out[3]))
                        needed.add(out[2])
            legs[team] = players
        end = when + timedelta(days=horizon_days(futures, league.get("sport", "nhl")))
        plan.append((tr, a_team, b_team, when, end, legs, pending or now < end))
    games = await load_games(db, league_id, needed)
    teams: dict[str, dict] = {}
    for tr, a_team, b_team, when, end, legs, pending in plan:
        for team in (a_team, b_team):
            teams.setdefault(team, {"trades": 0, "value": 0.0, "pending": 0, "rows": []})
        if pending:
            teams[a_team]["pending"] += 1
            teams[b_team]["pending"] += 1
            continue
        got = {t: sum(_production(ctx, games, t, pid, since, end, now) for pid, since in legs[t]) for t in (a_team, b_team)}
        for team, other in ((a_team, b_team), (b_team, a_team)):
            v = trade_value(got[team], got[other])
            t = teams[team]
            t["trades"] += 1
            t["value"] = round(t["value"] + v, 2)
            t["rows"].append({"trade_id": str(tr["_id"]), "value": v})
    for t in teams.values():
        rows = sorted(t.pop("rows"), key=lambda r: -r["value"])
        t["best"], t["worst"] = rows[:3], [r for r in rows[::-1][:3] if r["value"] < 0]
    return teams
