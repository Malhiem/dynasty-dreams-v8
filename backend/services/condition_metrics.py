"""Player-condition metrics split by position group.

A skater can only be judged on skater stats and a goalie only on goalie
stats. `fantasy_points`, `live_fantasy_points` and `games_played` apply to
both. The server enforces this when a trade with conditions is proposed and
again when conditions are evaluated.

Metric key -> player document field.
"""
from typing import Optional

SKATER_STAT_METRICS = {
    "nhl_goals": "goals",
    "nhl_assists": "assists",
    "nhl_points": "points",
    "nhl_plus_minus": "plus_minus",
    "nhl_penalty_minutes": "penalty_minutes",
    "nhl_power_play_goals": "power_play_goals",
    "nhl_power_play_points": "power_play_points",
    "nhl_short_handed_goals": "short_handed_goals",
    "nhl_short_handed_points": "short_handed_points",
    "nhl_game_winning_goals": "game_winning_goals",
    "nhl_shots": "shots",
    "nhl_hits": "hits",
    "nhl_blocked_shots": "blocked_shots",
    "nhl_faceoffs_won": "faceoffs_won",
}

GOALIE_STAT_METRICS = {
    "nhl_wins": "wins",
    "nhl_losses": "losses",
    "nhl_saves": "saves",
    "nhl_goals_against": "goals_against",
    "nhl_shutouts": "shutouts",
    "nhl_overtime_losses": "overtime_losses",
}

SHARED_PLAYER_METRICS = ("fantasy_points", "live_fantasy_points", "games_played")

# Scoring-config category key -> metric key, per position group.
SKATER_CATEGORY_TO_METRIC = {v: k for k, v in SKATER_STAT_METRICS.items()}
GOALIE_CATEGORY_TO_METRIC = {v: k for k, v in GOALIE_STAT_METRICS.items()}

ALL_PLAYER_METRICS = (
    set(SKATER_STAT_METRICS) | set(GOALIE_STAT_METRICS) | set(SHARED_PLAYER_METRICS)
)


def is_goalie(player: dict) -> bool:
    return player.get("player_type") == "goalie" or player.get("position") == "G"


def metric_group(metric: str) -> Optional[str]:
    """'skater' | 'goalie' | 'shared' | None (not a player metric)."""
    if metric in SKATER_STAT_METRICS:
        return "skater"
    if metric in GOALIE_STAT_METRICS:
        return "goalie"
    if metric in SHARED_PLAYER_METRICS:
        return "shared"
    return None


def metric_applies(player: dict, metric: str) -> bool:
    group = metric_group(metric)
    if group is None or group == "shared":
        return True
    return (group == "goalie") == is_goalie(player)


def metric_field(metric: str) -> Optional[str]:
    return SKATER_STAT_METRICS.get(metric) or GOALIE_STAT_METRICS.get(metric)


def allowed_metrics(player: dict, scoring_cfg: Optional[dict] = None) -> list:
    """Metrics valid for this player, limited to categories the league tracks."""
    goalie = is_goalie(player)
    cats = (scoring_cfg or {}).get("goalie_scoring" if goalie else "skater_scoring")
    mapping = GOALIE_CATEGORY_TO_METRIC if goalie else SKATER_CATEGORY_TO_METRIC
    out = [mapping[c] for c in (cats or {}) if c in mapping]
    return out + list(SHARED_PLAYER_METRICS)
