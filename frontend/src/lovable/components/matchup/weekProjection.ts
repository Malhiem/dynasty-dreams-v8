/** Projected vs actual for a closed week (API: GET /matchups/{league}/week-projection). */
export type ProjectionResult = "exceeded" | "met" | "below";

export interface PlayerProjection {
  player_id: string;
  scheduled_games: number;
  expected_games: number;
  games_played: number;
  projected: number;
  actual: number;
  difference: number;
  result: ProjectionResult;
  note: "injured" | "suspended" | "back_to_back" | null;
}

export interface TeamProjection {
  team_id: string;
  players: Record<string, PlayerProjection>;
  projected: number;
  actual: number;
  result: ProjectionResult;
}

export const RESULT_LABEL: Record<ProjectionResult, string> = {
  exceeded: "Exceeded projection",
  met: "Met projection",
  below: "Below projection",
};

export const RESULT_TONE: Record<ProjectionResult, string> = {
  exceeded: "text-success",
  met: "text-muted-foreground",
  below: "text-destructive",
};

export const signed = (n: number) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(1)}`;

/** Why a player's expected games differ from the team's schedule, if they do. */
export function projectionNote(p: PlayerProjection): string | null {
  if (p.note === "injured") return "Injured: not projected";
  if (p.note === "suspended") return "Suspended: not projected";
  if (p.note === "back_to_back") return `Back-to-back: ${p.expected_games} of ${p.scheduled_games} games`;
  return null;
}
