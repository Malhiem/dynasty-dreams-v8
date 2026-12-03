// Player condition metrics split by position group. A skater can only be
// judged on skater stats and a goalie on goalie stats; fantasy points and
// games played apply to both. Mirrors backend/services/condition_metrics.py
// and mobile/src/lib/tradeMaker.js.

export const SKATER_METRICS = [
  { category: "goals",             value: "nhl_goals",              label: "NHL goals",                 defaultThreshold: 30 },
  { category: "assists",           value: "nhl_assists",            label: "NHL assists",               defaultThreshold: 40 },
  { category: "points",            value: "nhl_points",             label: "NHL points (G+A)",          defaultThreshold: 60 },
  { category: "plus_minus",        value: "nhl_plus_minus",         label: "Plus/minus",                defaultThreshold: 15 },
  { category: "penalty_minutes",   value: "nhl_penalty_minutes",    label: "Penalty minutes",           defaultThreshold: 50 },
  { category: "power_play_goals",  value: "nhl_power_play_goals",   label: "Power-play goals",          defaultThreshold: 10 },
  { category: "power_play_points", value: "nhl_power_play_points",  label: "Power-play points",         defaultThreshold: 25 },
  { category: "short_handed_goals",  value: "nhl_short_handed_goals",  label: "Short-handed goals",    defaultThreshold: 2 },
  { category: "short_handed_points", value: "nhl_short_handed_points", label: "Short-handed points",   defaultThreshold: 5 },
  { category: "game_winning_goals",value: "nhl_game_winning_goals", label: "Game-winning goals",        defaultThreshold: 5 },
  { category: "shots",             value: "nhl_shots",              label: "Shots on goal",             defaultThreshold: 200 },
  { category: "hits",              value: "nhl_hits",               label: "Hits",                      defaultThreshold: 100 },
  { category: "blocked_shots",     value: "nhl_blocked_shots",      label: "Blocked shots",             defaultThreshold: 80 },
  { category: "faceoffs_won",      value: "nhl_faceoffs_won",       label: "Faceoffs won",              defaultThreshold: 400 },
];

export const GOALIE_METRICS = [
  { category: "wins",            value: "nhl_wins",            label: "Goalie wins",       defaultThreshold: 30 },
  { category: "losses",          value: "nhl_losses",          label: "Goalie losses",     defaultThreshold: 20 },
  { category: "saves",           value: "nhl_saves",           label: "Saves",             defaultThreshold: 1500 },
  { category: "goals_against",   value: "nhl_goals_against",   label: "Goals against",     defaultThreshold: 150 },
  { category: "shutouts",        value: "nhl_shutouts",        label: "Shutouts",          defaultThreshold: 4 },
  { category: "overtime_losses", value: "nhl_overtime_losses", label: "Overtime losses",   defaultThreshold: 5 },
];

export const SHARED_PLAYER_METRICS = [
  { value: "fantasy_points",      label: "Fantasy points (season)", defaultThreshold: 200 },
  { value: "live_fantasy_points", label: "Fantasy points (live)",   defaultThreshold: 200 },
  { value: "games_played",        label: "Games played",            defaultThreshold: 60 },
];

export function isGoalie(position) {
  return String(position || "").toUpperCase() === "G";
}

/** Metrics a player can be judged on. With no player picked only the shared metrics are offered. `scoring` is the league's
 * /scoring/config response; stat metrics are limited to the categories the
 * league tracks for that position group (all of them when it is unknown). */
export function playerMetricsFor(position, scoring) {
  // No player picked yet: only the stats that fit everyone.
  if (!position) return SHARED_PLAYER_METRICS.map((m) => ({ ...m, bool: false }));
  const goalie = isGoalie(position);
  const all = goalie ? GOALIE_METRICS : SKATER_METRICS;
  const tracked = scoring && (goalie ? scoring.goalie_scoring : scoring.skater_scoring);
  const keys = tracked && typeof tracked === "object" ? Object.keys(tracked) : null;
  const stats = keys ? all.filter((m) => keys.includes(m.category)) : all;
  return [...stats, ...SHARED_PLAYER_METRICS].map((m) => ({ ...m, bool: false }));
}
