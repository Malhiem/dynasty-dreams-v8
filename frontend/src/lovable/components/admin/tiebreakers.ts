/** Tiebreakers a league manager can use after "most wins" (mirrors backend services/standings_rank.py). */
export interface TiebreakerOption { id: string; label: string; hint: string }

export const TIEBREAKER_OPTIONS: TiebreakerOption[] = [
  { id: "head_to_head_wins", label: "Wins against the tied teams", hint: "Counts only games between the teams that are level on wins." },
  { id: "division_wins", label: "Wins in their own division", hint: "Games against teams in the same division." },
  { id: "conference_wins", label: "Wins in their own conference", hint: "Games against teams in the same conference." },
  { id: "points_for", label: "Most points scored", hint: "Season points, plus any points from games in progress." },
  { id: "head_to_head_points", label: "Points scored against the tied teams", hint: "Points scored in games between the teams that are level." },
];

export const DEFAULT_TIEBREAKERS = ["head_to_head_wins", "points_for", "head_to_head_points"];

/** The league's saved order, or the default when it has none. Unknown or repeated ids are dropped. */
export function activeTiebreakers(saved?: string[] | null): string[] {
  if (!saved) return [...DEFAULT_TIEBREAKERS];
  const known = new Set(TIEBREAKER_OPTIONS.map((o) => o.id));
  return saved.filter((id, i) => known.has(id) && saved.indexOf(id) === i);
}

export function move<T>(list: T[], index: number, by: -1 | 1): T[] {
  const to = index + by;
  if (to < 0 || to >= list.length) return list;
  const next = [...list];
  [next[index], next[to]] = [next[to], next[index]];
  return next;
}

export const sameOrder = (a: string[], b: string[]) => a.length === b.length && a.every((v, i) => v === b[i]);
