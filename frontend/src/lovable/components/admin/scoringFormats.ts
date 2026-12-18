/** Scoring formats a league can use, with the names shown to commissioners (keys match backend scoring_format). */
export const SCORING_FORMAT_LABELS: Record<string, string> = {
  rotisserie: "Rotisserie",
  points: "Points-Based",
  "h2h-points": "Head-to-Head Points",
  "h2h-categories": "Head-to-Head Most Categories (weekly win or loss)",
  "h2h-each": "Head-to-Head Each Category (categories won)",
};

/** Label for a stored format; older leagues may still carry a legacy value, which is shown as it is. */
export const scoringFormatLabel = (format?: string | null) =>
  (format && SCORING_FORMAT_LABELS[format]) || (format === "head_to_head" ? "Head to Head (legacy)" : format || "");
