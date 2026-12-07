/** A category league's playoff matchup is decided on categories won, so show that, not the fantasy points. */
export function bracketScoreLine(mu: { home_score?: number; away_score?: number; home_categories_won?: number | null; away_categories_won?: number | null }) {
  if (typeof mu.home_categories_won === "number" && typeof mu.away_categories_won === "number") {
    return `${mu.home_categories_won} - ${mu.away_categories_won} categories`;
  }
  return `${mu.home_score} - ${mu.away_score}`;
}
