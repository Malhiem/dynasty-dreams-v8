"""Roster legality rules shared by the compliance endpoint and the trade pre-set.

A roster is illegal when it has no players or more than `roster_spots`, is over the salary cap or under the cap floor
(when they are on),
has a healthy player on IR, or has a player on the minors who is over the league's age and games-played limits.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from utils.roster_rules import compute_minor_eligible

from bson import ObjectId

HEALTHY = ("", "healthy", "active", "ok")
PLAYER_FIELDS = {"name": 1, "position": 1, "games_played": 1, "birth_date": 1, "injury_status": 1, "injury_type": 1, "status": 1,
                 "player_type": 1, "salary": 1, "contract": 1, "cap_hit": 1}


def injury_of(player: dict) -> str:
    return str(player.get("injury_status") or player.get("status") or "").strip()


def is_healthy(player: dict) -> bool:
    return injury_of(player).lower() in HEALTHY


def age_of(player: dict) -> Optional[int]:
    bd = player.get("birth_date")
    if not bd:
        return None
    try:
        born = datetime.fromisoformat(bd.split("T")[0]) if isinstance(bd, str) else bd
        return (datetime.now(timezone.utc).replace(tzinfo=None) - born).days // 365
    except Exception:
        return None


def ir_eligibility(player: dict, league: dict) -> tuple[bool, Optional[str]]:
    """(eligible, reason when not). An injured player whose status the league accepts for IR (`ir_eligibility_modes`)."""
    if is_healthy(player):
        return False, f"{player.get('name')} is healthy, so he can't go on IR"
    modes = {str(m).upper() for m in league.get("ir_eligibility_modes") or []}
    if modes and injury_of(player).upper() not in modes:
        return False, f"{player.get('name')}'s status ({injury_of(player)}) isn't one of this league's IR statuses ({', '.join(sorted(modes))})"
    return True, None


def is_minor_eligible(player: dict, league: dict) -> bool:
    """The one prospect / minors rule, shared by the badge and the Minors check: a flagged prospect, or a player who is
    within BOTH league limits (age <= `minors_max_age` and career games <= `minors_max_career_games`). Going over
    either limit loses the status. Age falls back to the birth date and games to the season total when the backfilled
    fields are missing; a value that is still unknown counts as within the limit."""
    enriched = {**player, "age": player.get("age") if player.get("age") is not None else age_of(player),
                "career_games_played": player.get("career_games_played") if player.get("career_games_played") is not None else player.get("games_played")}
    return compute_minor_eligible(enriched, league)


def minors_eligibility(player: dict, league: dict) -> tuple[bool, Optional[str]]:
    """(eligible, reason when not). Within the league's minors limits on age AND career games (see `is_minor_eligible`)."""
    if is_minor_eligible(player, league):
        return True, None
    max_age = int(league.get("minors_max_age") or 22)
    max_games = int(league.get("minors_max_career_games") or 25)
    gp = player.get("career_games_played") if player.get("career_games_played") is not None else player.get("games_played")
    age = player.get("age") if player.get("age") is not None else age_of(player)
    return False, f"{player.get('name')} ({age}y, {gp} GP) exceeds the league's minors limits ({max_age}y / {max_games} GP)"


def section_capacity(league: dict, section: str) -> int:
    """Slots the league gives a section (0 = the section is disabled)."""
    key = {"ir": "ir_slots", "minors": "minors_spots", "bench": "bench_spots"}[section]
    return int(league.get(key) or 0)


def roster_reasons(league: dict, roster_ids: list, lineup: dict, players: dict, salary_used: Optional[float] = None) -> list[dict]:
    """Illegal-roster reasons for a roster (as it would stand), in the compliance endpoint's reason format."""
    reasons: list[dict] = []
    max_roster = int(league.get("roster_spots") or 25)
    if not roster_ids:
        reasons.append({"code": "empty_roster", "label": "Roster is empty",
                        "detail": f"Team has 0 players on the roster (league requires up to {max_roster}). Draft or claim players to field a lineup."})
    elif len(roster_ids) > max_roster:
        reasons.append({"code": "too_many_players", "label": "Too many players on the roster",
                        "detail": f"{len(roster_ids)} on roster vs limit {max_roster}"})
    cap = league.get("salary_cap")
    if league.get("salary_cap_enabled") and cap is not None and salary_used is not None and salary_used > cap:
        reasons.append({"code": "over_salary_cap", "label": "Over the salary cap", "detail": f"${salary_used:,.0f} used vs ${cap:,.0f} cap"})
    floor = league.get("cap_floor")
    if league.get("salary_cap_enabled") and league.get("cap_floor_enabled") and floor is not None and salary_used is not None and salary_used < floor:
        reasons.append({"code": "under_salary_floor", "label": "Under the salary floor", "detail": f"${salary_used:,.0f} used vs ${floor:,.0f} floor"})
    for pid in roster_ids:
        player, section = players.get(pid), ((lineup.get(pid) or {}).get("section") or "").lower()
        if not player:
            continue
        if section == "ir" and is_healthy(player):
            reasons.append({"code": "healthy_on_ir", "label": "Healthy player on IR",
                            "detail": f"{player.get('name')} is on IR but has no injury status", "player_id": pid, "player_name": player.get("name")})
        elif section == "minors":
            ok, why = minors_eligibility(player, league)
            if not ok:
                reasons.append({"code": "minor_ineligible", "label": "Minor league player ineligible to be on minors",
                                "detail": why, "player_id": pid, "player_name": player.get("name")})
    return reasons


async def load_players(db, ids: list) -> dict[str, dict]:
    oids = [ObjectId(i) for i in ids if ObjectId.is_valid(str(i))]
    return {str(p["_id"]): p async for p in db.players.find({"_id": {"$in": oids}}, PLAYER_FIELDS)}
