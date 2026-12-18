/** Tiebreakers a league manager can use after "most wins" (mirrors backend services/standings_rank.py). */
export interface TiebreakerOption { id: string; label: string; hint: string }

export const POINTS_OPTIONS: TiebreakerOption[] = [
  { id: "head_to_head_wins", label: "Wins against the tied teams", hint: "Counts only games between the teams that are level on wins." },
  { id: "division_wins", label: "Wins in their own division", hint: "Games against teams in the same division." },
  { id: "conference_wins", label: "Wins in their own conference", hint: "Games against teams in the same conference." },
  { id: "points_for", label: "Most points scored", hint: "Season points, plus any points from games in progress." },
  { id: "head_to_head_points", label: "Points scored against the tied teams", hint: "Points scored in games between the teams that are level." },
];

/** Category leagues decide each matchup by categories won, so ties are broken on categories won. */
export const CATEGORY_OPTIONS: TiebreakerOption[] = [
  { id: "category_wins", label: "Most categories won", hint: "Categories won across all of the season's matchups." },
  { id: "head_to_head_category_wins", label: "Categories won against the tied teams", hint: "Only matchups between the teams that are level." },
  { id: "division_category_wins", label: "Categories won in their own division", hint: "Matchups against teams in the same division." },
  { id: "conference_category_wins", label: "Categories won in their own conference", hint: "Matchups against teams in the same conference." },
  { id: "points_for", label: "Most points scored", hint: "Season points." },
];

export const TIEBREAKER_OPTIONS = POINTS_OPTIONS;
export const DEFAULT_TIEBREAKERS = ["head_to_head_wins", "points_for", "head_to_head_points"];
export const DEFAULT_CATEGORY_TIEBREAKERS = ["category_wins", "head_to_head_category_wins", "division_category_wins", "conference_category_wins", "points_for"];

/** A tied playoff matchup is settled on the same rules plus "higher seed" (the regular-season standings order). */
export const HIGHER_SEED: TiebreakerOption = { id: "higher_seed", label: "Higher regular-season seed", hint: "The team the regular-season standings rank higher, including their tiebreakers." };
export const DEFAULT_PLAYOFF_TIEBREAKERS = ["higher_seed"];

export const isCategoryLeague = (league?: { scoring_format?: string } | null) => (league?.scoring_format === "h2h-categories" || league?.scoring_format === "h2h-each");
export const optionsFor = (league?: { scoring_format?: string } | null) => (isCategoryLeague(league) ? CATEGORY_OPTIONS : POINTS_OPTIONS);
export const defaultsFor = (league?: { scoring_format?: string } | null) => [...(isCategoryLeague(league) ? DEFAULT_CATEGORY_TIEBREAKERS : DEFAULT_TIEBREAKERS)];

export const playoffOptionsFor = (league?: { scoring_format?: string } | null) => [HIGHER_SEED, ...optionsFor(league)];

/** The league's saved order, or its format's default when it has none or one that does not fit the format. */
export function activeTiebreakers(saved: string[] | null | undefined, league?: { scoring_format?: string } | null, playoff = false): string[] {
  const defaults = playoff ? [...DEFAULT_PLAYOFF_TIEBREAKERS] : defaultsFor(league);
  if (!saved) return defaults;
  const known = new Set((playoff ? playoffOptionsFor(league) : optionsFor(league)).map((o) => o.id));
  const clean = saved.filter((id, i) => known.has(id) && saved.indexOf(id) === i);
  return clean.length === saved.length ? clean : defaults;
}

export function move<T>(list: T[], index: number, by: -1 | 1): T[] {
  const to = index + by;
  if (to < 0 || to >= list.length) return list;
  const next = [...list];
  [next[index], next[to]] = [next[to], next[index]];
  return next;
}

export const sameOrder = (a: string[], b: string[]) => a.length === b.length && a.every((v, i) => v === b[i]);

/** What a category league's standings rank on: set by its scoring format (mirrors backend standings_basis). */
export const standingsBasis = (league?: { scoring_format?: string } | null) =>
  league?.scoring_format === "h2h-each" ? "category_record" : "matchup_record";

export const DEFAULT_STANDINGS_POINTS = { win: 2, tie: 1, loss: 0 };

/** Standings points per win / tie / loss in a category league: the league's own values, else 2-1-0. */
export function standingsPointsRule(league?: { standings_points?: Partial<typeof DEFAULT_STANDINGS_POINTS> | null } | null) {
  const own = league?.standings_points || {};
  const pick = (k: keyof typeof DEFAULT_STANDINGS_POINTS) => (typeof own[k] === "number" ? (own[k] as number) : DEFAULT_STANDINGS_POINTS[k]);
  return { win: pick("win"), tie: pick("tie"), loss: pick("loss") };
}
