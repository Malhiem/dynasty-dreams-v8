"""Skill rating system (ELO-based) for teams, users, and leagues.

Standard chess defaults: starting rating 1500, K-factor 32.

When a matchup completes, both team ratings are updated using the standard
ELO formula. A win against a higher-rated opponent yields more points than
a win against a lower-rated opponent. The K-factor is 32, or 48 while either
team has fewer than 10 rated matchups (the same value for both, so each
matchup stays zero-sum).

League difficulty: ratings travel with people. A team that is rated for the
first time starts from its owner's rating in their other leagues (pulled
toward 1500 until they have 20 rated matchups) instead of a flat 1500, so a
league of strong players has a higher average rating and beating its teams
is worth more. A league's rating is the average of its teams, which now
reflects who is in it. Leagues with no members who have played elsewhere
still start at 1500 and are only comparable through their members.

A league can opt out (`elo_enabled: false`): its matchups are not rated and
its past results are left out of every user rating, league rating and
percentile. Test sandbox leagues are never rated.

User rating = simple average of every team rating they have ever had
in leagues that count.

League rating = simple average of every team in that league's current rating.

Tier mapping (platform-wide percentile of teams in qualifying leagues: at
least 4 teams, not a sandbox, not opted out; a team or user needs 5 rated
matchups to be placed, until then the tier is "Unranked"):
    Rookie         bottom 20%
    Contender      20-40%
    Veteran        40-60%
    All-Star       60-80%
    Hall of Famer  80-95%
    Elite          95-99%
    Legend         top 1%
"""
from datetime import datetime, timezone
from typing import List, Optional

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

router = APIRouter()
_deps: dict = {}

# ─── Constants ────────────────────────────────────────────────
START_RATING = 1500.0
K_FACTOR = 32.0
PROVISIONAL_K = 48.0              # while either team has fewer than PROVISIONAL_MATCHUPS rated matchups
PROVISIONAL_MATCHUPS = 10
ENTRY_CONFIDENCE_MATCHUPS = 20    # rated matchups before an owner's rating is fully trusted as a starting point
MIN_TEAMS_FOR_TIERS = 4
MIN_MATCHUPS_FOR_TIER = 5
UNRANKED = "Unranked"

# Lowest-to-highest tiers. Each tuple = (min_percentile_inclusive, max_percentile_exclusive, name).
TIERS: List[tuple] = [
    (0.0, 20.0, "Rookie"),
    (20.0, 40.0, "Contender"),
    (40.0, 60.0, "Veteran"),
    (60.0, 80.0, "All-Star"),
    (80.0, 95.0, "Hall of Famer"),
    (95.0, 99.0, "Elite"),
    (99.0, 100.0001, "Legend"),
]


def setup(deps: dict) -> None:
    _deps.update(deps)


# ─── Pure helpers ─────────────────────────────────────────────
def expected_score(rating_a: float, rating_b: float) -> float:
    """Standard ELO expected-score: 1 / (1 + 10^((Rb - Ra) / 400))."""
    return 1.0 / (1.0 + 10 ** ((rating_b - rating_a) / 400.0))


def update_pair(rating_a: float, rating_b: float, score_a: float, k: float = K_FACTOR) -> tuple:
    """Return (new_a, new_b, delta_a) given score_a ∈ {0, 0.5, 1}."""
    ea = expected_score(rating_a, rating_b)
    delta_a = k * (score_a - ea)
    return rating_a + delta_a, rating_b - delta_a, delta_a


def league_is_rated(league: Optional[dict]) -> bool:
    """A league's matchups are rated unless it opted out or is a test sandbox."""
    return bool(league) and league.get("elo_enabled") is not False and not league.get("is_test_sandbox")


def k_for(history_len_a: int, history_len_b: int) -> float:
    """One K for the matchup (so it stays zero-sum): higher while either team is new."""
    return PROVISIONAL_K if min(history_len_a, history_len_b) < PROVISIONAL_MATCHUPS else K_FACTOR


def entry_rating(teams: list) -> float:
    """What a first-time team starts from: its owner's rating across their other rated teams, weighted by matchups
    played and pulled toward 1500 until they have ENTRY_CONFIDENCE_MATCHUPS of them."""
    played = sum(len(t.get("rating_history") or []) for t in teams)
    if not played:
        return START_RATING
    mean = sum(float(t.get("rating") or START_RATING) * len(t.get("rating_history") or []) for t in teams) / played
    trust = min(1.0, played / ENTRY_CONFIDENCE_MATCHUPS)
    return START_RATING + (mean - START_RATING) * trust


def tier_for_percentile(p: float) -> str:
    """Map a 0-100 percentile to a tier name."""
    if p is None:
        return "Rookie"
    for lo, hi, name in TIERS:
        if lo <= p < hi:
            return name
    return "Legend"


# ─── Matchup ELO application ───────────────────────────────────
async def apply_matchup_elo(league_id: str, matchup: dict) -> Optional[dict]:
    """Update both teams' ratings after a matchup completes.

    Called from `simulate_week()` immediately after a matchup is marked
    completed. Idempotent guard: if matchup.elo_applied is already true,
    skips. Returns the delta dict or None when skipped.
    """
    db = _deps["db"]
    if not matchup or matchup.get("elo_applied"):
        return None
    home_id = matchup.get("home_team_id")
    away_id = matchup.get("away_team_id")
    winner = matchup.get("winner")
    if not home_id or not away_id:
        return None

    league = await db.leagues.find_one({"_id": ObjectId(league_id)}, {"elo_enabled": 1, "is_test_sandbox": 1})
    if not league_is_rated(league):
        return None
    home = await db.teams.find_one({"_id": ObjectId(home_id)}, {"rating": 1, "name": 1, "owner_id": 1, "rating_history": 1})
    away = await db.teams.find_one({"_id": ObjectId(away_id)}, {"rating": 1, "name": 1, "owner_id": 1, "rating_history": 1})
    if not home or not away:
        return None
    home_r = await _starting_rating(db, home)
    away_r = await _starting_rating(db, away)
    k = k_for(len(home.get("rating_history") or []), len(away.get("rating_history") or []))

    if winner == home_id:
        score_h = 1.0
    elif winner == away_id:
        score_h = 0.0
    else:
        score_h = 0.5  # tie

    new_h, new_a, delta_h = update_pair(home_r, away_r, score_h, k)
    now = datetime.now(timezone.utc)
    hist_entry_h = {
        "at": now, "matchup_id": str(matchup.get("_id")),
        "league_id": league_id,
        "week": matchup.get("week"),
        "opponent_id": away_id, "opponent_name": away.get("name"),
        "opponent_rating_before": away_r,
        "rating_before": home_r, "rating_after": new_h,
        "delta": delta_h, "score": score_h, "k": k,
        "result": "W" if score_h == 1.0 else ("L" if score_h == 0.0 else "T"),
    }
    hist_entry_a = {
        "at": now, "matchup_id": str(matchup.get("_id")),
        "league_id": league_id,
        "week": matchup.get("week"),
        "opponent_id": home_id, "opponent_name": home.get("name"),
        "opponent_rating_before": home_r,
        "rating_before": away_r, "rating_after": new_a,
        "delta": -delta_h, "score": 1.0 - score_h, "k": k,
        "result": "W" if score_h == 0.0 else ("L" if score_h == 1.0 else "T"),
    }
    await db.teams.update_one(
        {"_id": ObjectId(home_id)},
        {"$set": {"rating": round(new_h, 2), "rating_updated_at": now},
         "$push": {"rating_history": hist_entry_h},
         "$max": {"peak_rating": round(new_h, 2)}},
    )
    await db.teams.update_one(
        {"_id": ObjectId(away_id)},
        {"$set": {"rating": round(new_a, 2), "rating_updated_at": now},
         "$push": {"rating_history": hist_entry_a},
         "$max": {"peak_rating": round(new_a, 2)}},
    )
    if matchup.get("_id"):
        await db.matchups.update_one(
            {"_id": matchup["_id"]},
            {"$set": {"elo_applied": True,
                      "elo_home_delta": round(delta_h, 2),
                      "elo_away_delta": round(-delta_h, 2),
                      "elo_home_rating_after": round(new_h, 1),
                      "elo_away_rating_after": round(new_a, 1)}},
        )
    return {
        "home_id": home_id, "away_id": away_id,
        "home_before": home_r, "away_before": away_r,
        "home_after": new_h, "away_after": new_a,
        "delta": delta_h,
    }


async def _starting_rating(db, team: dict) -> float:
    """The team's current rating, or, if it has never been rated, what its owner brings from other leagues."""
    if team.get("rating_history") or (team.get("rating") and float(team["rating"]) != START_RATING):
        return float(team.get("rating") or START_RATING)
    owner = team.get("owner_id")
    if not owner:
        return START_RATING
    mine = await db.teams.find({"owner_id": owner, "_id": {"$ne": team["_id"]}},
                               {"rating": 1, "rating_history": 1, "league_id": 1}).to_list(200)
    counted = {str(x["_id"]) async for x in db.leagues.find(
        {"_id": {"$in": [ObjectId(t["league_id"]) for t in mine if t.get("league_id")]},
         "elo_enabled": {"$ne": False}, "is_test_sandbox": {"$ne": True}}, {"_id": 1})}
    return entry_rating([t for t in mine if t.get("league_id") in counted])


# ─── Percentile cache ─────────────────────────────────────────
_percentile_cache: dict = {"at": None, "teams": [], "leagues": []}


async def _load_pool() -> dict:
    """Ratings of teams in qualifying leagues (not a sandbox, not opted out, at least MIN_TEAMS_FOR_TIERS teams),
    for percentiles: each placed team (MIN_MATCHUPS_FOR_TIER rated matchups) and each league's average.

    Cached for 60s to keep tier lookups cheap.
    """
    db = _deps["db"]
    now = datetime.now(timezone.utc)
    if _percentile_cache["at"] and (now - _percentile_cache["at"]).total_seconds() < 60:
        return _percentile_cache
    ids = [str(l["_id"]) async for l in db.leagues.find(
        {"elo_enabled": {"$ne": False}, "is_test_sandbox": {"$ne": True}}, {"_id": 1})]
    teams: List[float] = []
    leagues: List[float] = []
    async for row in db.teams.aggregate([
        {"$match": {"league_id": {"$in": ids}}},
        {"$group": {"_id": "$league_id", "teams": {"$push": {
            "r": {"$ifNull": ["$rating", START_RATING]},
            "n": {"$size": {"$ifNull": ["$rating_history", []]}}}}}},
    ]):
        members = row["teams"]
        if len(members) < MIN_TEAMS_FOR_TIERS:
            continue
        teams.extend(float(m["r"]) for m in members if m["n"] >= MIN_MATCHUPS_FOR_TIER)
        if any(m["n"] for m in members):
            leagues.append(sum(float(m["r"]) for m in members) / len(members))
    _percentile_cache.update({"at": now, "teams": sorted(teams), "leagues": sorted(leagues)})
    return _percentile_cache


async def _all_team_ratings() -> List[float]:
    return (await _load_pool())["teams"]


async def _all_league_ratings() -> List[float]:
    return (await _load_pool())["leagues"]


def placement(rating: float, matchups_rated: int, pool: List[float]) -> tuple:
    """(percentile, tier) - "Unranked" until the team or user has MIN_MATCHUPS_FOR_TIER rated matchups."""
    if matchups_rated < MIN_MATCHUPS_FOR_TIER or not pool:
        return None, UNRANKED
    pct = _percentile_of(rating, pool)
    return pct, tier_for_percentile(pct)


def _percentile_of(rating: float, sorted_ratings: List[float]) -> float:
    """Return the 0-100 percentile of `rating` within `sorted_ratings`."""
    if not sorted_ratings:
        return 50.0
    # Count strictly lower + half of equal (mid-rank for ties)
    lo = 0
    hi = len(sorted_ratings)
    while lo < hi:
        mid = (lo + hi) // 2
        if sorted_ratings[mid] < rating:
            lo = mid + 1
        else:
            hi = mid
    lower = lo
    # count how many equal
    hi2 = lo
    while hi2 < len(sorted_ratings) and sorted_ratings[hi2] == rating:
        hi2 += 1
    equal = hi2 - lo
    return ((lower + 0.5 * equal) / len(sorted_ratings)) * 100.0


# ─── Endpoints ────────────────────────────────────────────────
async def _optional_user(request: Request):
    try:
        return await _deps["get_current_user"](request)
    except HTTPException:
        return None


async def _is_member(user: Optional[dict], league_id: str) -> bool:
    if not user:
        return False
    from routes.league_guards import require_league_member
    try:
        await require_league_member(_deps["db"], user, league_id)
        return True
    except HTTPException:
        return False


def _round_pct(pct: Optional[float]) -> Optional[float]:
    return None if pct is None else round(pct, 1)


@router.get("/teams/{team_id}/rating")
async def team_rating(team_id: str, request: Request):
    """A team's rating. A private league's teams are visible to its members only, and only members see the
    match-by-match history (it names opponents)."""
    db = _deps["db"]
    _safe_object_id = _deps["_safe_object_id"]
    team = await db.teams.find_one(
        {"_id": _safe_object_id(team_id, "team_id")},
        {"rating": 1, "rating_history": 1, "peak_rating": 1, "name": 1, "league_id": 1},
    )
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    league = await db.leagues.find_one({"_id": ObjectId(team["league_id"])}, {"is_private": 1, "elo_enabled": 1, "is_test_sandbox": 1}) if team.get("league_id") else None
    member = await _is_member(await _optional_user(request), team.get("league_id") or "")
    if not league_is_rated(league) or (league.get("is_private") and not member):
        raise HTTPException(status_code=404, detail="Team not found")
    rating = float(team.get("rating") or START_RATING)
    history = team.get("rating_history") or []
    pct, tier = placement(rating, len(history), await _all_team_ratings())
    return {
        "team_id": team_id,
        "team_name": team.get("name"),
        "rating": round(rating, 1),
        "peak_rating": round(float(team.get("peak_rating") or rating), 1),
        "percentile": _round_pct(pct),
        "tier": tier,
        "provisional": tier == UNRANKED,
        "history": [
            {**h, "at": h.get("at").isoformat() if h.get("at") else None}
            for h in history[-50:]
        ] if member else [],
        "matchups_rated": len(history),
    }


@router.get("/users/me/rating")
async def my_rating(request: Request):
    user = await _deps["get_current_user"](request)
    return await _user_rating_payload(user, user)


@router.get("/users/{user_id}/rating")
async def user_rating(user_id: str, request: Request):
    db = _deps["db"]
    _safe_object_id = _deps["_safe_object_id"]
    user = await db.users.find_one({"_id": _safe_object_id(user_id, "user_id")})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return await _user_rating_payload(user, await _optional_user(request))


@router.get("/u/{username}/rating")
async def user_rating_by_username(username: str, request: Request):
    """Public rating lookup by username (case-insensitive)."""
    import re
    db = _deps["db"]
    user = await db.users.find_one(
        {"username": {"$regex": f"^{re.escape(username.strip())}$", "$options": "i"}},
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return await _user_rating_payload(user, await _optional_user(request))


async def _user_rating_payload(user: dict, viewer: Optional[dict] = None) -> dict:
    """User rating = arithmetic mean of every team rating they have had in leagues that count, averaged across
    each team's lifetime (every rating_history entry).

    Falls back to per-team current rating if rating_history is empty. Private leagues count toward the number
    but are only named (team, league) to the user themselves.
    """
    db = _deps["db"]
    user_id = user["_id"] if isinstance(user["_id"], str) else str(user["_id"])
    own = bool(viewer) and str(viewer["_id"]) == user_id
    teams = await db.teams.find(
        {"owner_id": user_id},
        {"rating": 1, "rating_history": 1, "peak_rating": 1, "name": 1, "league_id": 1},
    ).to_list(200)
    leagues = {str(l["_id"]): l async for l in db.leagues.find(
        {"_id": {"$in": [ObjectId(t["league_id"]) for t in teams if t.get("league_id")]}},
        {"is_private": 1, "elo_enabled": 1, "is_test_sandbox": 1})}
    teams = [t for t in teams if league_is_rated(leagues.get(t.get("league_id")))]

    sample_sum = 0.0
    sample_count = 0
    team_payloads = []
    peak = 0.0
    for t in teams:
        hist = t.get("rating_history") or []
        if hist:
            for h in hist:
                sample_sum += float(h.get("rating_after") or START_RATING)
                sample_count += 1
        else:
            sample_sum += float(t.get("rating") or START_RATING)
            sample_count += 1
        cur = float(t.get("rating") or START_RATING)
        peak = max(peak, float(t.get("peak_rating") or cur))
        if own or not leagues[t["league_id"]].get("is_private"):
            team_payloads.append({
                "team_id": str(t["_id"]),
                "team_name": t.get("name"),
                "league_id": t.get("league_id"),
                "rating": round(cur, 1),
                "peak_rating": round(float(t.get("peak_rating") or cur), 1),
                "matchups_rated": len(hist),
            })

    rated_matchups = sum(len(t.get("rating_history") or []) for t in teams)
    avg = sample_sum / sample_count if sample_count else START_RATING
    pct, tier = placement(avg, rated_matchups, await _all_team_ratings())
    return {
        "user_id": str(user["_id"]),
        "username": user.get("username"),
        "rating": round(avg, 1),
        "peak_rating": round(peak or avg, 1),
        "percentile": _round_pct(pct),
        "tier": tier,
        "provisional": tier == UNRANKED,
        "matchups_rated": rated_matchups,
        "matchups_needed": max(0, MIN_MATCHUPS_FOR_TIER - rated_matchups),
        "teams_count": len(team_payloads),
        "samples": sample_count,
        "teams": team_payloads,
    }


@router.get("/leagues/{league_id}/rating")
async def league_rating(league_id: str, request: Request):
    """A league's rating (members only): the average of its teams, which reflects who plays in it."""
    from routes.league_guards import require_league_member
    db = _deps["db"]
    _safe_object_id = _deps["_safe_object_id"]
    user = await _deps["get_current_user"](request)
    league = await db.leagues.find_one({"_id": _safe_object_id(league_id, "league_id")})
    if not league:
        raise HTTPException(status_code=404, detail="League not found")
    await require_league_member(db, user, league_id)
    if not league_is_rated(league):
        return {"league_id": league_id, "league_name": league.get("name"), "enabled": False,
                "reason": "This league is not rated (it opted out of ELO or is a test league)."}
    teams = await db.teams.find(
        {"league_id": league_id}, {"rating": 1, "name": 1, "peak_rating": 1, "rating_history": 1},
    ).to_list(200)
    if not teams:
        return {
            "league_id": league_id,
            "league_name": league.get("name"),
            "enabled": True,
            "rating": START_RATING, "percentile": None,
            "tier": UNRANKED,
            "teams_count": 0, "team_ratings": [],
        }
    ratings = [float(t.get("rating") or START_RATING) for t in teams]
    avg = sum(ratings) / len(ratings)
    played = any(t.get("rating_history") for t in teams)
    pct, tier = placement(avg, MIN_MATCHUPS_FOR_TIER if played and len(teams) >= MIN_TEAMS_FOR_TIERS else 0,
                          await _all_league_ratings())
    return {
        "league_id": league_id,
        "league_name": league.get("name"),
        "enabled": True,
        "rating": round(avg, 1),
        "percentile": _round_pct(pct),
        "tier": tier,
        "teams_count": len(teams),
        "team_ratings": [
            {"team_id": str(t["_id"]), "team_name": t.get("name"),
             "rating": round(float(t.get("rating") or START_RATING), 1)}
            for t in sorted(teams, key=lambda x: -(x.get("rating") or 0))
        ],
    }


@router.get("/ratings/tiers")
async def tier_definitions():
    """Static tier metadata for the frontend."""
    return {
        "tiers": [
            {"name": name, "min_percentile": lo, "max_percentile": hi}
            for lo, hi, name in TIERS
        ],
        "start_rating": START_RATING,
        "k_factor": K_FACTOR,
        "provisional_k_factor": PROVISIONAL_K,
        "min_matchups_for_tier": MIN_MATCHUPS_FOR_TIER,
        "min_teams_for_tiers": MIN_TEAMS_FOR_TIERS,
    }
