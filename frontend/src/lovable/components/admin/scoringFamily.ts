/** Which settings and awards a scoring format calls for (mirrors backend services/standings_rank.scoring_family). */
export type ScoringFamily = "points" | "categories" | "roto";

export function scoringFamily(league?: { scoring_format?: string } | null): ScoringFamily {
  const format = league?.scoring_format;
  if (format === "h2h-categories" || format === "h2h-each") return "categories";
  return format === "rotisserie" ? "roto" : "points";
}

/** Point values (and the playoff MVP, which is points-based) only mean something in a points league. */
export const usesPointValues = (family: ScoringFamily) => family === "points";
