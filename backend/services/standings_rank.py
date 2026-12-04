"""Ranking teams for standings, division/conference ranks and playoff seeding,
and for crowning division and conference winners.

Shared ranking (`rank_teams`), best first:
  1. most wins;
  2. most wins against the other teams tied with them;
  3. most points scored (season, plus any live points);
  4. most points scored against the other teams tied with them.
A final sort on team id only keeps the order stable when two teams are level on all of it.

Winner crown (`crown_order`): most wins, then most wins against teams in the same
division (or conference), then most points scored.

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


def _against(h2h: Optional[HeadToHead], team: dict, others: List[dict], field: str) -> float:
    mine = (h2h or {}).get(str(team["_id"]), {})
    return sum(mine.get(str(o["_id"]), {}).get(field, 0) for o in others if o is not team)


def rank_teams(teams: List[dict], h2h: Optional[HeadToHead] = None) -> List[dict]:
    """Teams best first, by the rule in the module docstring."""
    by_wins: Dict[int, List[dict]] = defaultdict(list)
    for t in teams:
        by_wins[_wins(t)].append(t)
    ranked: List[dict] = []
    for wins in sorted(by_wins, reverse=True):
        tied = by_wins[wins]
        ranked.extend(sorted(tied, key=lambda t: (
            -_against(h2h, t, tied, "wins"),
            -points_scored(t),
            -_against(h2h, t, tied, "points"),
            str(t.get("_id") or ""),
        )))
    return ranked


def crown_order(teams: List[dict], group_wins: Dict[str, int]) -> List[dict]:
    """Teams of one division or conference, best first: wins, wins inside the group, points scored.
    `group_wins` maps team id to wins against teams in that same division or conference."""
    return sorted(teams, key=lambda t: (
        -_wins(t), -int(group_wins.get(str(t["_id"]), 0) or 0), -float(t.get("points_for", 0) or 0),
        str(t.get("_id") or ""),
    ))
