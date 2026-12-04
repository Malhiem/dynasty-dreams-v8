"""Ranking teams for standings, division/conference ranks and playoff seeding,
and for crowning division winners.

Shared ranking (`rank_teams`), best first: most wins, then the league's tiebreakers in the
order its league manager chose (`standings_tiebreakers`, one of TIEBREAKER_OPTIONS each). The
default is: wins against the other tied teams, points scored (season, plus any live points),
points scored against the other tied teams. A final sort on team id only keeps the order
stable when two teams are level on all of it.

A division winner is the team ranked 1st among that division's teams by the same rule.

Head-to-head comes from the closed regular-season matchup rows, so a re-scored
or commissioner-adjusted result is counted as it now stands.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, Iterable, List, Optional

# {team_id: {opponent_id: {"wins": n, "points": scored against that opponent}}}
HeadToHead = Dict[str, Dict[str, Dict[str, float]]]


def _wins(team: dict) -> int:
    return int(team.get("wins", 0) or 0)


def points_scored(team: dict) -> float:
    return float(team.get("points_for", 0) or 0) + float(team.get("live_points", 0) or 0)


def head_to_head(matchups: Iterable[dict]) -> HeadToHead:
    """Wins and points scored between each pair of teams, from closed regular-season matchups."""
    table: HeadToHead = defaultdict(lambda: defaultdict(lambda: {"wins": 0, "points": 0.0}))
    for m in matchups:
        if m.get("status") not in ("completed", "final") or m.get("is_playoff") or m.get("is_consolation"):
            continue
        home, away = m.get("home_team_id"), m.get("away_team_id")
        if not home or not away:
            continue
        hs, as_ = float(m.get("home_score") or 0), float(m.get("away_score") or 0)
        table[home][away]["points"] += hs
        table[away][home]["points"] += as_
        winner = m.get("winner")
        if winner not in (home, away):          # no recorded winner: points leagues fall back to the score
            winner = home if hs > as_ else away if as_ > hs else None
        if winner:
            table[winner][home if winner == away else away]["wins"] += 1
    return table


async def load_head_to_head(db, league_id: str) -> HeadToHead:
    rows = await db.matchups.find(
        {"league_id": league_id, "status": {"$in": ["completed", "final"]},
         "is_playoff": {"$ne": True}, "is_consolation": {"$ne": True}},
        {"home_team_id": 1, "away_team_id": 1, "home_score": 1, "away_score": 1, "winner": 1,
         "status": 1, "is_playoff": 1, "is_consolation": 1}).to_list(10000)
    return head_to_head(rows)


# What a league manager can choose to break ties on wins, in the order they pick.
TIEBREAKER_OPTIONS = {
    "head_to_head_wins": "Most wins against the other tied teams",
    "division_wins": "Most wins against teams in their own division",
    "conference_wins": "Most wins against teams in their own conference",
    "points_for": "Most points scored",
    "head_to_head_points": "Most points scored against the other tied teams",
}
DEFAULT_TIEBREAKERS = ["head_to_head_wins", "points_for", "head_to_head_points"]


def valid_tiebreakers(value) -> bool:
    return (isinstance(value, list) and len(value) == len(set(value))
            and all(v in TIEBREAKER_OPTIONS for v in value))


def tiebreaker_order(league: Optional[dict]) -> List[str]:
    """The league's chosen order, or the default when it has none (or a stale one)."""
    chosen = (league or {}).get("standings_tiebreakers")
    return list(chosen) if valid_tiebreakers(chosen) else list(DEFAULT_TIEBREAKERS)


def _against(h2h: Optional[HeadToHead], team: dict, others: List[dict], field: str) -> float:
    mine = (h2h or {}).get(str(team["_id"]), {})
    return sum(mine.get(str(o["_id"]), {}).get(field, 0) for o in others if o is not team)


def _wins_in_group(h2h: Optional[HeadToHead], team: dict, group_of: Dict[str, object]) -> float:
    """Wins against every team that shares the team's division (or conference)."""
    group = group_of.get(str(team["_id"]))
    if not group:
        return 0
    return sum(rec.get("wins", 0) for opp, rec in (h2h or {}).get(str(team["_id"]), {}).items()
               if group_of.get(opp) == group)


def rank_teams(teams: List[dict], h2h: Optional[HeadToHead] = None, league: Optional[dict] = None,
               universe: Optional[List[dict]] = None) -> List[dict]:
    """Teams best first: most wins, then the league's tiebreakers in its chosen order.
    `universe` is every team in the league, used to find divisions and conferences when
    `teams` is only one of them."""
    order = tiebreaker_order(league)
    everyone = universe if universe is not None else teams
    division_of = {str(t["_id"]): t.get("division") for t in everyone}
    conference_of = {str(t["_id"]): t.get("conference") for t in everyone}
    by_wins: Dict[int, List[dict]] = defaultdict(list)
    for t in teams:
        by_wins[_wins(t)].append(t)

    def value(name: str, t: dict, tied: List[dict]) -> float:
        if name == "head_to_head_wins":
            return _against(h2h, t, tied, "wins")
        if name == "head_to_head_points":
            return _against(h2h, t, tied, "points")
        if name == "division_wins":
            return _wins_in_group(h2h, t, division_of)
        if name == "conference_wins":
            return _wins_in_group(h2h, t, conference_of)
        return points_scored(t)

    ranked: List[dict] = []
    for wins in sorted(by_wins, reverse=True):
        tied = by_wins[wins]
        ranked.extend(sorted(tied, key=lambda t: tuple(-value(n, t, tied) for n in order) + (str(t.get("_id") or ""),)))
    return ranked
