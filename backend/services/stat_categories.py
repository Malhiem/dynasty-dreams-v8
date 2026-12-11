"""Scoring categories: label, abbreviation, and the player/game-log fields each one is read from.

League scoring configs name categories by id (`blocks`, `shots_on_goal`, `shorthanded_points`...), while player
documents and game logs use their own field names (`blocked_shots`, `shots`/`sog`...). This module is the one place
that maps between them, so the trade card can show every category a league scores and have it add up to the
fantasy points.
"""
from __future__ import annotations

from typing import Optional

# id: (label, abbreviation, player-field aliases in preference order, game-log field aliases)
CATEGORIES: dict[str, tuple] = {
    "goals": ("Goals", "G", ("goals",), ("goals",)),
    "assists": ("Assists", "A", ("assists",), ("assists",)),
    "points": ("Points", "PTS", ("points",), ("points",)),
    "plus_minus": ("Plus/Minus", "+/-", ("plus_minus",), ("plus_minus",)),
    "games_played": ("Games Played", "GP", ("games_played", "gp"), ()),
    "shots": ("Shots on Goal", "SOG", ("shots", "shots_on_goal", "sog"), ("sog",)),
    "shots_on_goal": ("Shots on Goal", "SOG", ("shots_on_goal", "shots", "sog"), ("sog",)),
    "hits": ("Hits", "HIT", ("hits",), ("hits",)),
    "blocks": ("Blocked Shots", "BLK", ("blocks", "blocked_shots"), ("blocks",)),
    "blocked_shots": ("Blocked Shots", "BLK", ("blocked_shots", "blocks"), ("blocks",)),
    "penalty_minutes": ("Penalty Minutes", "PIM", ("penalty_minutes", "pim"), ("pim",)),
    "giveaways": ("Giveaways", "GV", ("giveaways",), ("giveaways",)),
    "takeaways": ("Takeaways", "TK", ("takeaways",), ("takeaways",)),
    "faceoffs_won": ("Faceoffs Won", "FOW", ("faceoffs_won",), ("faceoffs_won",)),
    "faceoffs_lost": ("Faceoffs Lost", "FOL", ("faceoffs_lost",), ("faceoffs_lost",)),
    "power_play_goals": ("Power Play Goals", "PPG", ("power_play_goals", "ppg"), ("ppg",)),
    "power_play_assists": ("Power Play Assists", "PPA", ("power_play_assists",), ("ppa",)),
    "power_play_points": ("Power Play Points", "PPP", ("power_play_points", "ppp"), ("ppp",)),
    "short_handed_goals": ("Short-Handed Goals", "SHG", ("short_handed_goals", "shorthanded_goals", "shg"), ("shg",)),
    "shorthanded_goals": ("Short-Handed Goals", "SHG", ("shorthanded_goals", "short_handed_goals", "shg"), ("shg",)),
    "short_handed_points": ("Short-Handed Points", "SHP", ("short_handed_points", "shorthanded_points", "shp"), ("shp",)),
    "shorthanded_points": ("Short-Handed Points", "SHP", ("shorthanded_points", "short_handed_points", "shp"), ("shp",)),
    "game_winning_goals": ("Game-Winning Goals", "GWG", ("game_winning_goals", "gwg"), ("gwg",)),
    "shootout_goals": ("Shootout Goals", "SOG*", ("shootout_goals",), ("shootout_goals",)),
    "wins": ("Wins", "W", ("wins",), ("wins",)),
    "losses": ("Losses", "L", ("losses",), ("losses",)),
    "overtime_losses": ("Overtime Losses", "OTL", ("overtime_losses",), ("overtime_losses",)),
    "saves": ("Saves", "SV", ("saves",), ("saves",)),
    "goals_against": ("Goals Against", "GA", ("goals_against",), ("goals_against",)),
    "shutouts": ("Shutouts", "SO", ("shutouts",), ("shutouts",)),
    "save_pct": ("Save %", "SV%", ("save_pct", "save_percentage"), ()),
    "goals_against_avg": ("Goals Against Avg", "GAA", ("goals_against_avg",), ()),
}
RATE_KEYS = {"save_pct", "goals_against_avg"}   # not additive: shown as the player's figure, never summed over a window


def label_of(key: str) -> tuple[str, str]:
    """(label, abbreviation); unknown ids get a readable fallback so a custom category is still shown."""
    entry = CATEGORIES.get(key)
    return (entry[0], entry[1]) if entry else (key.replace("_", " ").title(), key.upper()[:5])


def read_player_field(source: dict, key: str) -> Optional[float]:
    """The category's value from a player (or stat bucket) dict, trying each alias; None when none is present."""
    for alias in (CATEGORIES.get(key) or ((), (), (key,)))[2]:
        if source.get(alias) is not None:
            try:
                return float(source[alias])
            except (TypeError, ValueError):
                return None
    return None


def scored_keys(weights: dict) -> list[str]:
    """The categories a league actually scores (non-zero weight), de-duplicated by label, in registry order."""
    keys = [k for k, w in (weights or {}).items() if w]
    order = {k: i for i, k in enumerate(CATEGORIES)}
    keys.sort(key=lambda k: order.get(k, len(order)))
    seen, out = set(), []
    for k in keys:
        label = label_of(k)[0]
        if label not in seen:
            seen.add(label)
            out.append(k)
    return out
