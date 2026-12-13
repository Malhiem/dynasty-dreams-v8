"""Trade appraisal (internal admin tool for trade disputes) + player projections.

Everything under `/trade-analyzer` needs the admin tier: it values trades across leagues and is not offered to members.
`GET /trade-analyzer/trades/{trade_id}` appraises a real trade; `POST /trade-analyzer/analyze` appraises a hypothetical one.
`/players/{id}/projections` stays a member endpoint.

Value model (deterministic — no LLM):
  - Player value = projected ROS fantasy points × positional scarcity multiplier
  - Pick value = round-based curve × year-discount (0.85 ** offset)
  - FAAB value = $ × 0.4 (rough peg: $50 FAAB ≈ 1 R5 pick)
  - Salary retention = retained $ pro-rated against player's value

Values are as of now (today's projections and ratings), not as of the day the trade was made, and age is not part of the model.
"""
from datetime import datetime, timezone
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

from services.trade_value import _sides as trade_sides

router = APIRouter()
_deps: dict = {}

# Round-based pick value curve (R1 = 100, decreases). Tuned for redraft + dynasty.
PICK_ROUND_VALUE = {
    1: 100.0, 2: 60.0, 3: 40.0, 4: 28.0, 5: 20.0,
    6: 15.0, 7: 11.0, 8: 8.0, 9: 6.0, 10: 4.5,
    11: 3.5, 12: 3.0, 13: 2.5, 14: 2.0, 15: 1.5,
}

YEAR_DISCOUNT = 0.85          # per future year offset
FAAB_PER_DOLLAR = 0.4         # value units per FAAB $

# Positional scarcity multipliers (rough heuristic — top scoring positions
# are scarcer relative to FPTS production).
POSITION_SCARCITY = {
    "C": 1.10, "LW": 1.00, "RW": 1.00, "D": 1.05,
    "LD": 1.05, "RD": 1.05, "G": 1.20,
}


def setup(deps: dict) -> None:
    _deps.update(deps)


def _db():
    return _deps["db"]


async def _get_user(request):
    return await _deps["get_current_user"](request)


async def _require_admin(request: Request) -> dict:
    """The signed-in user, who must hold the admin tier. A read-only view-as session can never use admin tools."""
    from services.admin_access import has_tier
    user = await _get_user(request)
    if user.get("_impersonation_mode") == "read_only":
        raise HTTPException(status_code=403, detail="Exit view-as mode to use admin tools")
    if not has_tier(user, "admin"):
        raise HTTPException(status_code=403, detail="Requires admin access")
    return user


# -----------------------------------------------------------------------------
# Player projections
# -----------------------------------------------------------------------------

async def _player_blended_fpg(db, player: dict, scoring_cfg: Optional[dict]) -> dict:
    """Compute blended fantasy-points-per-game for a player.
    Returns {season_fpg, recent_fpg, blended_fpg, gp_season, gp_recent, source}.
    """
    is_goalie = (player.get("position") == "G") or (player.get("player_type") == "goalie")
    calc = _deps["calculate_fantasy_points"]

    # Season totals from the player doc
    season_payload = {
        "goals": player.get("goals", 0), "assists": player.get("assists", 0),
        "points": player.get("points", 0), "plus_minus": player.get("plus_minus", 0),
        "shots": player.get("shots", 0),
        "ppg": player.get("power_play_goals", 0),
        "ppp": player.get("power_play_points", 0),
        "shg": player.get("short_handed_goals", 0),
        "pim": player.get("penalty_minutes", 0),
        "saves": player.get("saves", 0),
        "goals_against": player.get("goals_against", 0),
        "wins": player.get("wins", 0),
        "shutouts": player.get("shutouts", 0),
        "games_played": player.get("games_played", 0),
        "position": player.get("position") or "C",
        "player_type": "goalie" if is_goalie else "skater",
    }
    gp_season = max(0, int(player.get("games_played") or 0))
    season_fpts = calc(season_payload, scoring_cfg)
    season_fpg = (season_fpts / gp_season) if gp_season > 0 else 0.0

    # Recent — last 14 days from player_game_logs
    from datetime import timedelta
    cutoff = datetime.now(timezone.utc) - timedelta(days=14)
    cursor = db.player_game_logs.find({
        "player_id": str(player["_id"]) if isinstance(player.get("_id"), ObjectId) else player.get("_id"),
        "date_dt": {"$gte": cutoff},
    })
    agg = {k: 0 for k in [
        "games_played", "goals", "assists", "points", "plus_minus", "shots",
        "ppg", "shg", "ppp", "shp", "pim",
        "saves", "goals_against", "wins", "losses", "shutouts",
    ]}
    async for g in cursor:
        agg["games_played"] += 1
        agg["goals"] += g.get("goals", 0) or 0
        agg["assists"] += g.get("assists", 0) or 0
        agg["points"] += g.get("points", 0) or 0
        agg["plus_minus"] += g.get("plus_minus", 0) or 0
        agg["shots"] += g.get("sog", 0) or 0
        agg["ppg"] += g.get("ppg", 0) or 0
        agg["ppp"] += g.get("ppp", 0) or 0
        agg["pim"] += g.get("pim", 0) or 0
        agg["saves"] += g.get("saves", 0) or 0
        agg["goals_against"] += g.get("goals_against", 0) or 0
        agg["wins"] += g.get("wins", 0) or 0
        agg["losses"] += g.get("losses", 0) or 0
        agg["shutouts"] += g.get("shutouts", 0) or 0
    gp_recent = agg["games_played"]
    agg["position"] = player.get("position") or "C"
    agg["player_type"] = "goalie" if is_goalie else "skater"
    recent_fpts = calc(agg, scoring_cfg)
    recent_fpg = (recent_fpts / gp_recent) if gp_recent > 0 else 0.0

    # Blended: 60% season, 40% recent (when recent has data)
    if gp_recent > 0:
        blended = 0.6 * season_fpg + 0.4 * recent_fpg
        source = "blended"
    else:
        blended = season_fpg
        source = "season_only"

    return {
        "season_fpg": round(season_fpg, 2),
        "recent_fpg": round(recent_fpg, 2),
        "blended_fpg": round(blended, 2),
        "gp_season": gp_season,
        "gp_recent": gp_recent,
        "source": source,
    }


def _games_remaining_estimate(gp_season: int, league: Optional[dict]) -> int:
    """Estimate remaining NHL games for a player. Uses 82-game season minus
    GP, clamped to [0, 82]. Honors league.regular_season_games override."""
    season_total = 82
    if league and league.get("regular_season_games"):
        season_total = int(league["regular_season_games"])
    return max(0, season_total - gp_season)


def _scarcity_mult(position: Optional[str]) -> float:
    if not position:
        return 1.0
    return POSITION_SCARCITY.get(position.upper(), 1.0)


async def _value_player(
    db, player: dict, scoring_cfg: Optional[dict], league: Optional[dict],
) -> dict:
    bf = await _player_blended_fpg(db, player, scoring_cfg)
    gr = _games_remaining_estimate(bf["gp_season"], league)
    proj_ros = bf["blended_fpg"] * gr
    scarcity = _scarcity_mult(player.get("position"))
    raw_value = proj_ros * scarcity
    return {
        "player_id": str(player["_id"]),
        "name": player.get("name"),
        "team": player.get("team"),
        "position": player.get("position"),
        "blended_fpg": bf["blended_fpg"],
        "season_fpg": bf["season_fpg"],
        "recent_fpg": bf["recent_fpg"],
        "games_remaining": gr,
        "projected_ros_fpts": round(proj_ros, 1),
        "scarcity_mult": scarcity,
        "value": round(raw_value, 1),
        "source": bf["source"],
    }


def _value_pick(pick: dict) -> dict:
    """Value a draft pick. `pick` shape: {round, year, slot?, league_id, ...}.
    Slot reduces value linearly within a round (1.00 → 0.60 by end of round).
    Future years get a YEAR_DISCOUNT compounding penalty.
    """
    rnd = int(pick.get("round") or 1)
    year = int(pick.get("year") or datetime.now(timezone.utc).year)
    slot = pick.get("slot")
    teams_in_round = int(pick.get("teams_in_round") or 12)

    base = PICK_ROUND_VALUE.get(rnd, max(1.0, 1.5 - 0.1 * (rnd - 14)))
    slot_mult = 1.0
    if slot is not None:
        # Pick #1 in round → 1.00, last pick → 0.60
        position_in_round = max(0, min(slot - 1, teams_in_round - 1))
        slot_mult = 1.0 - (0.4 * (position_in_round / max(1, teams_in_round - 1)))

    current_year = datetime.now(timezone.utc).year
    year_offset = max(0, year - current_year)
    year_mult = YEAR_DISCOUNT ** year_offset

    value = base * slot_mult * year_mult
    return {
        "round": rnd,
        "year": year,
        "slot": slot,
        "base_value": base,
        "slot_mult": round(slot_mult, 2),
        "year_mult": round(year_mult, 2),
        "value": round(value, 1),
        "label": f"{year} R{rnd}" + (f".{slot:02d}" if slot else ""),
    }


@router.post("/trade-analyzer/value-player")
async def value_player_endpoint(payload: dict, request: Request):
    """Admin tier: value a single player against a league's scoring."""
    db = _db()
    await _require_admin(request)
    pid = payload.get("player_id")
    league_id = payload.get("league_id")
    if not pid:
        raise HTTPException(status_code=400, detail="player_id required")
    try:
        player = await db.players.find_one({"_id": ObjectId(pid)})
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid player_id")
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")
    scoring_cfg = await db.scoring_configs.find_one({"league_id": league_id}) if league_id else None
    league = None
    if league_id:
        try:
            league = await db.leagues.find_one({"_id": ObjectId(league_id)})
        except Exception:
            league = None
    return await _value_player(db, player, scoring_cfg, league)


@router.post("/trade-analyzer/value-pick")
async def value_pick_endpoint(payload: dict, request: Request):
    """Admin tier: value a single draft pick."""
    await _require_admin(request)
    if "round" not in payload:
        raise HTTPException(status_code=400, detail="round required")
    return _value_pick(payload)


# -----------------------------------------------------------------------------
# Player projections endpoint
# -----------------------------------------------------------------------------
@router.get("/players/{player_id}/projections")
async def get_player_projections(
    player_id: str, request: Request,
    league_id: Optional[str] = None, horizon: str = "ros",
):
    """Return player projections.
    horizon: "ros" (rest-of-season, default) | "weekly" (current week, ~3.5 games)
    """
    db = _db()
    await _get_user(request)
    try:
        player = await db.players.find_one({"_id": ObjectId(player_id)})
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid player_id")
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    scoring_cfg = await db.scoring_configs.find_one({"league_id": league_id}) if league_id else None
    league = None
    if league_id:
        try:
            league = await db.leagues.find_one({"_id": ObjectId(league_id)})
        except Exception:
            league = None

    bf = await _player_blended_fpg(db, player, scoring_cfg)
    gr = _games_remaining_estimate(bf["gp_season"], league)

    # ROS projection
    proj_ros = bf["blended_fpg"] * gr
    # Weekly projection: assume ~3.5 games in a 7-day fantasy week
    games_per_week = 3.5
    proj_week = bf["blended_fpg"] * games_per_week

    return {
        "player_id": player_id,
        "league_id": league_id,
        "horizon": horizon,
        "blended_fpg": bf["blended_fpg"],
        "season_fpg": bf["season_fpg"],
        "recent_fpg": bf["recent_fpg"],
        "gp_season": bf["gp_season"],
        "gp_recent": bf["gp_recent"],
        "games_remaining": gr,
        "projected_ros_fpts": round(proj_ros, 1),
        "projected_week_fpts": round(proj_week, 1),
        "games_per_week_assumed": games_per_week,
        "source": bf["source"],
    }


# -----------------------------------------------------------------------------
# Full trade analysis (paywalled)
# -----------------------------------------------------------------------------
async def _value_side(
    db, side: dict, scoring_cfg: Optional[dict], league: Optional[dict],
) -> dict:
    """Value one side of a trade. side shape:
    { "team_id": str, "players": [player_id], "picks": [{round,year,slot?}],
      "faab": int, "salary_retentions": [{player_id, amount}] }
    Returns total value + per-asset breakdown.
    """
    out_players, out_picks = [], []
    total = 0.0

    # Players
    for pid in (side.get("players") or []):
        try:
            p = await db.players.find_one({"_id": ObjectId(pid)})
        except Exception:
            continue
        if not p:
            continue
        v = await _value_player(db, p, scoring_cfg, league)
        out_players.append(v)
        total += v["value"]

    # Picks
    for pk in (side.get("picks") or []):
        v = _value_pick(pk)
        out_picks.append(v)
        total += v["value"]

    # FAAB
    faab = float(side.get("faab") or 0)
    faab_value = faab * FAAB_PER_DOLLAR

    # Salary retentions — value paid by THIS side (cost of retention)
    retention_cost = 0.0
    for r in (side.get("salary_retentions") or []):
        retention_cost += float(r.get("amount") or 0) * (FAAB_PER_DOLLAR / 1_000_000.0)
        # 1M retained ≈ $1 FAAB equivalent — heuristic; salary cap leagues vary widely

    side_total = total + faab_value - retention_cost

    return {
        "team_id": side.get("team_id"),
        "players": out_players,
        "picks": out_picks,
        "faab": faab,
        "faab_value": round(faab_value, 1),
        "retention_cost": round(retention_cost, 1),
        "asset_value_total": round(total, 1),
        "total_value": round(side_total, 1),
    }


async def _appraise(db, league_id: Optional[str], side_a: dict, side_b: dict) -> dict:
    """Value two bundles. Each side is what that side SENDS, so a side comes out ahead when the other side's bundle
    is worth more: delta > 0 means side A comes out ahead by delta, and `winner` names the side that does."""
    scoring_cfg = await db.scoring_configs.find_one({"league_id": league_id}) if league_id else None
    league = None
    if league_id:
        try:
            league = await db.leagues.find_one({"_id": ObjectId(league_id)})
        except Exception:
            league = None
    a_eval = await _value_side(db, side_a, scoring_cfg, league)
    b_eval = await _value_side(db, side_b, scoring_cfg, league)
    a_total, b_total = a_eval["total_value"], b_eval["total_value"]
    delta = round(b_total - a_total, 1)
    bigger = max(abs(a_total), abs(b_total), 1.0)
    fairness_pct = round(100.0 * (1.0 - abs(delta) / bigger), 1)
    verdict = ("Fair Trade" if fairness_pct >= 90 else "Slightly Lopsided" if fairness_pct >= 75
               else "Lopsided" if fairness_pct >= 60 else "Heavily Lopsided")
    return {"league_id": league_id, "side_a": a_eval, "side_b": b_eval, "delta": delta,
            "winner": "a" if delta > 0 else "b" if delta < 0 else "tie", "fairness_pct": fairness_pct, "verdict": verdict}


@router.post("/trade-analyzer/analyze")
async def analyze_trade(payload: dict, request: Request):
    """Admin tier: appraise a hypothetical trade.

    Body shape (each side is what that side sends):
    {
      "league_id": "...",
      "side_a": {team_id, players[], picks[], faab, salary_retentions[]},
      "side_b": {team_id, players[], picks[], faab, salary_retentions[]}
    }
    """
    await _require_admin(request)
    side_a = payload.get("side_a") or {}
    side_b = payload.get("side_b") or {}
    if not (side_a.get("players") or side_a.get("picks") or side_a.get("faab")):
        raise HTTPException(status_code=400, detail="side_a is empty")
    if not (side_b.get("players") or side_b.get("picks") or side_b.get("faab")):
        raise HTTPException(status_code=400, detail="side_b is empty")
    return await _appraise(_db(), payload.get("league_id"), side_a, side_b)


async def _bundle(db, assets: list) -> tuple[dict, list, list]:
    """A trade's assets in the analyzer's shape, the salary retained on them, and the assets that could not be valued."""
    side, retained, unvalued = {"players": [], "picks": []}, [], []
    for a in assets:
        if a.get("kind") == "player" and a.get("player_id"):
            side["players"].append(str(a["player_id"]))
            if float(a.get("salary_retained_pct") or 0):
                retained.append({"player_id": str(a["player_id"]), "pct": float(a["salary_retained_pct"])})
        elif a.get("kind") == "pick":
            row = None
            if a.get("pick_id"):
                try:
                    row = await db.draft_picks.find_one({"_id": ObjectId(str(a["pick_id"]))})
                except Exception:
                    row = None
            rnd, year = (row or {}).get("round") or a.get("pick_round"), (row or {}).get("year") or a.get("pick_year")
            try:
                side["picks"].append({"round": int(rnd), "year": int(year) if year else None})
            except (TypeError, ValueError):
                unvalued.append({"kind": "pick", "pick_id": a.get("pick_id")})
        else:
            unvalued.append({"kind": a.get("kind"), "player_id": a.get("player_id"), "pick_id": a.get("pick_id")})
    return side, retained, unvalued


async def _team_name(db, trade: dict, team_id: str, *keys: str) -> Optional[str]:
    for k in keys:
        if trade.get(k):
            return trade[k]
    try:
        team = await db.teams.find_one({"_id": ObjectId(team_id)}, {"name": 1})
    except Exception:
        team = None
    return (team or {}).get("name")


@router.get("/trade-analyzer/trades/{trade_id}")
async def appraise_trade(trade_id: str, request: Request):
    """Admin tier: appraise a real trade, whatever its status, for a dispute. Each team's `net` is what it receives
    minus what it sends, so the favoured team is the one with the positive net."""
    await _require_admin(request)
    db = _db()
    try:
        trade = await db.trades.find_one({"_id": ObjectId(trade_id)})
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid trade id")
    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")
    sides = trade_sides(trade)
    if not sides:
        raise HTTPException(status_code=422, detail="This trade has no two-team asset lists to appraise")
    p_team, p_assets, t_team, t_assets = sides
    (p_side, p_ret, p_unvalued), (t_side, t_ret, t_unvalued) = await _bundle(db, p_assets), await _bundle(db, t_assets)
    out = await _appraise(db, trade.get("league_id"), p_side, t_side)
    valued = {x["player_id"] for ev in (out["side_a"], out["side_b"]) for x in ev["players"]}
    missing = [pid for pid in p_side["players"] + t_side["players"] if pid not in valued]
    league = None
    try:
        league = await db.leagues.find_one({"_id": ObjectId(trade.get("league_id"))}, {"name": 1})
    except Exception:
        pass
    p_total, t_total = out["side_a"]["total_value"], out["side_b"]["total_value"]
    teams = [
        {"role": "proposer", "team_id": p_team, "team_name": await _team_name(db, trade, p_team, "proposer_team_name"),
         "sends": out["side_a"], "sends_value": p_total, "receives_value": t_total, "net": round(t_total - p_total, 1), "retained": p_ret},
        {"role": "target", "team_id": t_team, "team_name": await _team_name(db, trade, t_team, "target_team_name", "receiver_team_name"),
         "sends": out["side_b"], "sends_value": t_total, "receives_value": p_total, "net": round(p_total - t_total, 1), "retained": t_ret},
    ]
    return {
        "trade": {"id": trade_id, "league_id": trade.get("league_id"), "league_name": (league or {}).get("name"), "status": trade.get("status"),
                  "submitted_at": trade.get("submitted_at") or trade.get("created_at"), "processed_at": trade.get("processed_at") or trade.get("executed_at")},
        "teams": teams,
        "favored_team_id": None if out["winner"] == "tie" else p_team if out["winner"] == "a" else t_team,
        "fairness_pct": out["fairness_pct"], "verdict": out["verdict"],
        "values_as_of": datetime.now(timezone.utc).isoformat(),
        "unvalued_assets": p_unvalued + t_unvalued + [{"kind": "player", "player_id": pid} for pid in missing],
        "notes": ["Values use today's projections and ratings, not those from the day of the trade; age is not part of this model.",
                  "Salary retention is listed but not valued."],
    }
