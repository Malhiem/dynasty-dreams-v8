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


def points_from_stats(stats: dict, goalie: bool, scoring_cfg: Optional[dict]) -> float:
    """Fantasy points for a set of stats under a league's scoring settings
    (the league's `scoring_configs` document); the platform defaults when none."""
    from routes.scoring import DEFAULT_SKATER_SCORING, DEFAULT_GOALIE_SCORING
    cfg = scoring_cfg or {}
    weights = cfg.get("goalie_scoring" if goalie else "skater_scoring") or (
        DEFAULT_GOALIE_SCORING if goalie else DEFAULT_SKATER_SCORING)
    return round(sum(float(stats.get(k, 0) or 0) * float(w) for k, w in weights.items()), 1)


# A game in these states is still being played; its stats are not in the
# official season totals yet.
IN_PROGRESS_STATES = ("LIVE", "CRIT")


def season_fantasy_points(player: dict, scoring_cfg: Optional[dict]) -> float:
    """Season fantasy points from the player's season stats under the league's
    scoring. The stored `fantasy_points` is only used when the player has no
    season stats to compute from."""
    if any(player.get(k) for k in ("games_played", "goals", "wins", "saves")):
        return points_from_stats(player, is_goalie(player), scoring_cfg)
    return float(player.get("fantasy_points", 0) or 0)


def stat_view(player: dict) -> dict:
    """The player's season stats as one flat dict: top-level fields, filled in
    from `season_stats` where the top level has none."""
    return {**(player.get("season_stats") or {}), **{k: v for k, v in player.items() if v is not None}}


async def league_scoring(db, league_id) -> Optional[dict]:
    """The league's `scoring_configs` document (None: platform defaults)."""
    if not league_id:
        return None
    return await db.scoring_configs.find_one({"league_id": str(league_id)})


async def season_points_in_league(db, player: dict, league_id) -> float:
    """Season fantasy points for a player under a league's scoring. Use this,
    not the stored `players.fantasy_points`, which nothing keeps current."""
    return season_fantasy_points(stat_view(player), await league_scoring(db, league_id))


def live_fantasy_points(player: dict, scoring_cfg: Optional[dict]) -> float:
    """Season fantasy points plus the games being played right now, so the
    number moves during a game and does not count a game twice once the
    official totals include it."""
    live = sum(
        points_from_stats(ls, is_goalie(player), scoring_cfg)
        for ls in (player.get("live_stats") or {}).values()
        if ls.get("game_state") in IN_PROGRESS_STATES
    )
    return round(season_fantasy_points(player, scoring_cfg) + live, 1)
