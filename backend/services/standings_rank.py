"""Ranking teams for standings, division/conference ranks and playoff seeding,
and for crowning division winners.

Shared ranking (`rank_teams`), best first: most wins, then the league's tiebreakers in the
order its league manager chose (`standings_tiebreakers`, each one of POINTS_OPTIONS or, in a
category league, CATEGORY_OPTIONS). The points-league default is: wins against the other tied teams, points scored (season, plus any live points),
points scored against the other tied teams. The category-league default is: most categories won,
categories won against the other tied teams, categories won inside the division, inside the conference,
points scored. A final sort on team id only keeps the order
stable when two teams are level on all of it.

A division winner is the team ranked 1st among that division's teams by the same rule.

Head-to-head comes from the closed regular-season matchup rows, so a re-scored
or commissioner-adjusted result is counted as it now stands.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Dict, Iterable, List, Optional

# {team_id: {opponent_id: {"wins": n, "points": scored against that opponent,
#                          "cat_wins": categories won against that opponent}}}
HeadToHead = Dict[str, Dict[str, Dict[str, float]]]


def _wins(team: dict) -> int:
    return int(team.get("wins", 0) or 0)


def points_scored(team: dict) -> float:
    return float(team.get("points_for", 0) or 0) + float(team.get("live_points", 0) or 0)


def head_to_head(matchups: Iterable[dict]) -> HeadToHead:
    """Wins and points scored between each pair of teams, from closed regular-season matchups."""
    table: HeadToHead = defaultdict(lambda: defaultdict(lambda: {"wins": 0, "points": 0.0, "cat_wins": 0}))
    for m in matchups:
        if m.get("status") not in ("completed", "final") or m.get("is_playoff") or m.get("is_consolation"):
            continue
        home, away = m.get("home_team_id"), m.get("away_team_id")
        if not home or not away:
            continue
        hs, as_ = float(m.get("home_score") or 0), float(m.get("away_score") or 0)
        table[home][away]["points"] += hs
        table[away][home]["points"] += as_
        table[home][away]["cat_wins"] += int(m.get("home_categories_won") or 0)
        table[away][home]["cat_wins"] += int(m.get("away_categories_won") or 0)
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
         "home_categories_won": 1, "away_categories_won": 1, "status": 1, "is_playoff": 1, "is_consolation": 1}).to_list(10000)
    return head_to_head(rows)


# What a league manager can choose to break ties on wins, in the order they pick. Points leagues
# and category leagues (matchups decided by categories won) have their own rules.
POINTS_OPTIONS = {
    "head_to_head_wins": "Most wins against the other tied teams",
    "division_wins": "Most wins against teams in their own division",
    "conference_wins": "Most wins against teams in their own conference",
    "points_for": "Most points scored",
    "head_to_head_points": "Most points scored against the other tied teams",
}
CATEGORY_OPTIONS = {
    "category_wins": "Most categories won",
    "head_to_head_category_wins": "Most categories won against the other tied teams",
    "division_category_wins": "Most categories won against teams in their own division",
    "conference_category_wins": "Most categories won against teams in their own conference",
    "points_for": "Most points scored",
}
TIEBREAKER_OPTIONS = {**POINTS_OPTIONS, **CATEGORY_OPTIONS}
DEFAULT_TIEBREAKERS = ["head_to_head_wins", "points_for", "head_to_head_points"]
DEFAULT_CATEGORY_TIEBREAKERS = ["category_wins", "head_to_head_category_wins", "division_category_wins",
                                "conference_category_wins", "points_for"]


def is_category_league(league: Optional[dict]) -> bool:
    return (league or {}).get("scoring_format") in ("h2h-categories", "h2h-each")


def uses_category_matchups(league: Optional[dict]) -> bool:
    """Weekly matchups decided on categories (head-to-head categories and each category)."""
    return (league or {}).get("scoring_format") in ("h2h-categories", "h2h-each")


def standings_basis(league: Optional[dict]) -> str:
    """What a category league's standings are ranked on, set by its scoring format: "Head-to-Head Each Category"
    counts every category won (`category_record`); "Head-to-Head Most Categories" gives the week to whoever takes
    more categories and counts that (`matchup_record`). Every other format ranks on matchup wins."""
    return "category_record" if (league or {}).get("scoring_format") == "h2h-each" else "matchup_record"


DEFAULT_STANDINGS_POINTS = {"win": 2, "tie": 1, "loss": 0}


def standings_points_rule(league: Optional[dict]) -> Dict[str, float]:
    """Standings points per win / tie / loss in a category league: the league's own values, else 2-1-0."""
    chosen = (league or {}).get("standings_points") or {}
    return {k: (chosen[k] if isinstance(chosen.get(k), (int, float)) and not isinstance(chosen.get(k), bool) else v)
            for k, v in DEFAULT_STANDINGS_POINTS.items()}


def valid_standings_points(value) -> bool:
    return (isinstance(value, dict) and set(value) <= set(DEFAULT_STANDINGS_POINTS)
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 10 for v in value.values()))


def standings_points(team: dict, league: Optional[dict]) -> float:
    """A team's standings points: its wins, ties and losses (categories or matchups, as the league's
    standings basis says) times the league's points per win / tie / loss."""
    rule = standings_points_rule(league)
    if standings_basis(league) == "category_record":
        w, t, l = (int(team.get(k) or 0) for k in ("category_wins", "category_ties", "category_losses"))
    else:
        w, t, l = (int(team.get(k) or 0) for k in ("wins", "ties", "losses"))
    return w * rule["win"] + t * rule["tie"] + l * rule["loss"]


def games_back(leader: Optional[dict], team: Optional[dict], league: Optional[dict] = None) -> float:
    """How far a team is behind the leader, in wins. 0.0 for the leader.
    Ranked on matchup wins (every league but a category league using the category record): half the gap
    in (wins minus losses). A category league whose record is its category record: the gap in standings
    points divided by the points a win is worth (6 points back with 2 per win is 3 games back)."""
    if leader is None or team is None:
        return 0.0
    if is_category_league(league) and standings_basis(league) == "category_record":
        per_win = standings_points_rule(league)["win"] or 1
        return max(0.0, round((standings_points(leader, league) - standings_points(team, league)) / per_win, 1))
    lw, ll = int(leader.get("wins") or 0), int(leader.get("losses") or 0)
    tw, tl = int(team.get("wins") or 0), int(team.get("losses") or 0)
    return max(0.0, round(((lw - tw) + (tl - ll)) / 2.0, 1))


def scoring_family(league: Optional[dict]) -> str:
    """Which settings and awards a league's scoring format calls for:
    "points" (total points, head-to-head points), "categories" (head-to-head categories / each category)
    or "roto" (rotisserie, ranked on category totals). Anything unrecognised counts as points."""
    fmt = (league or {}).get("scoring_format")
    if fmt in ("h2h-categories", "h2h-each"):
        return "categories"
    return "roto" if fmt == "rotisserie" else "points"


def options_for(league: Optional[dict]) -> Dict[str, str]:
    return CATEGORY_OPTIONS if is_category_league(league) else POINTS_OPTIONS


def default_tiebreakers(league: Optional[dict]) -> List[str]:
    return list(DEFAULT_CATEGORY_TIEBREAKERS if is_category_league(league) else DEFAULT_TIEBREAKERS)


# Playoff ties: the same rules plus "higher seed" (the regular-season standings order), judged on regular-season data.
HIGHER_SEED = "higher_seed"
DEFAULT_PLAYOFF_TIEBREAKERS = [HIGHER_SEED]


def playoff_options_for(league: Optional[dict]) -> Dict[str, str]:
    return {HIGHER_SEED: "Higher regular-season seed", **options_for(league)}


def playoff_tiebreaker_order(league: Optional[dict]) -> List[str]:
    """The league's order for breaking a tied playoff matchup, else the higher seed."""
    chosen = (league or {}).get("playoff_tiebreakers")
    return list(chosen) if valid_tiebreakers(chosen, playoff_options_for(league)) else list(DEFAULT_PLAYOFF_TIEBREAKERS)


def valid_tiebreakers(value, options: Optional[Dict[str, str]] = None) -> bool:
    return (isinstance(value, list) and len(value) == len(set(value))
            and all(v in (options or TIEBREAKER_OPTIONS) for v in value))


def tiebreaker_order(league: Optional[dict]) -> List[str]:
    """The league's chosen order, or its format's default when it has none (or one that does not
    fit the format, such as points rules left over after switching to categories)."""
    chosen = (league or {}).get("standings_tiebreakers")
    return list(chosen) if valid_tiebreakers(chosen, options_for(league)) else default_tiebreakers(league)


def _against(h2h: Optional[HeadToHead], team: dict, others: List[dict], field: str) -> float:
    mine = (h2h or {}).get(str(team["_id"]), {})
    return sum(mine.get(str(o["_id"]), {}).get(field, 0) for o in others if o is not team)


def _wins_in_group(h2h: Optional[HeadToHead], team: dict, group_of: Dict[str, object], field: str = "wins") -> float:
    """Wins (or categories won) against every team that shares the team's division (or conference)."""
    group = group_of.get(str(team["_id"]))
    if not group:
        return 0
    return sum(rec.get(field, 0) for opp, rec in (h2h or {}).get(str(team["_id"]), {}).items()
               if group_of.get(opp) == group)


def rank_teams(teams: List[dict], h2h: Optional[HeadToHead] = None, league: Optional[dict] = None,
               universe: Optional[List[dict]] = None, id_decides: bool = True, primary_decides: bool = True) -> List[dict]:
    """Teams best first: most wins, then the league's tiebreakers in its chosen order.
    `universe` is every team in the league, used to find divisions and conferences when
    `teams` is only one of them."""
    order = tiebreaker_order(league)
    everyone = universe if universe is not None else teams
    division_of = {str(t["_id"]): t.get("division") for t in everyone}
    conference_of = {str(t["_id"]): t.get("conference") for t in everyone}
        # Category leagues are ranked on standings points (2 per win and 1 per tie unless the league says otherwise).
    primary = (lambda t: standings_points(t, league)) if is_category_league(league) else _wins
    by_wins: Dict[int, List[dict]] = defaultdict(list)
    for t in teams:
        by_wins[primary(t) if primary_decides else 0].append(t)

    def value(name: str, t: dict, tied: List[dict]) -> float:
        if name == "head_to_head_wins":
            return _against(h2h, t, tied, "wins")
        if name == "head_to_head_points":
            return _against(h2h, t, tied, "points")
        if name == "division_wins":
            return _wins_in_group(h2h, t, division_of)
        if name == "conference_wins":
            return _wins_in_group(h2h, t, conference_of)
        if name == "category_wins":
            return sum(rec.get("cat_wins", 0) for rec in (h2h or {}).get(str(t["_id"]), {}).values())
        if name == "head_to_head_category_wins":
            return _against(h2h, t, tied, "cat_wins")
        if name == "division_category_wins":
            return _wins_in_group(h2h, t, division_of, "cat_wins")
        if name == "conference_category_wins":
            return _wins_in_group(h2h, t, conference_of, "cat_wins")
        return points_scored(t)

    ranked: List[dict] = []
    for wins in sorted(by_wins, reverse=True):
        tied = by_wins[wins]
        ranked.extend(sorted(tied, key=lambda t: tuple(-value(n, t, tied) for n in order) + ((str(t.get("_id") or ""),) if id_decides else ())))
    return ranked


def break_tie(home: dict, away: dict, h2h: Optional[HeadToHead] = None, league: Optional[dict] = None,
              universe: Optional[List[dict]] = None) -> Optional[str]:
    """Which of two teams a tied playoff matchup goes to, by the league's playoff tiebreakers in the order its
    manager set (default: the higher regular-season seed). Each rule is judged on regular-season data; the first one
    that separates the teams decides. None when none of them do (the commissioner then marks the winner)."""

    def separated(ranked_ab: List[dict], ranked_ba: List[dict]) -> Optional[str]:
        return str(ranked_ab[0]["_id"]) if ranked_ab[0] is ranked_ba[0] else None

    for rule in playoff_tiebreaker_order(league):
        if rule == HIGHER_SEED:
            winner = separated(rank_teams([home, away], h2h, league, universe, id_decides=False),
                               rank_teams([away, home], h2h, league, universe, id_decides=False))
        else:
            only = {**(league or {}), "standings_tiebreakers": [rule]}
            winner = separated(rank_teams([home, away], h2h, only, universe, id_decides=False, primary_decides=False),
                               rank_teams([away, home], h2h, only, universe, id_decides=False, primary_decides=False))
        if winner:
            return winner
    return None
