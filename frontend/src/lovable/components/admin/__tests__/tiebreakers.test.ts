import { CATEGORY_OPTIONS, DEFAULT_CATEGORY_TIEBREAKERS, DEFAULT_TIEBREAKERS, POINTS_OPTIONS, activeTiebreakers, isCategoryLeague, standingsBasis, standingsPointsRule, playoffOptionsFor, defaultsFor, move, optionsFor, sameOrder } from "../tiebreakers";

const points = { scoring_format: "head_to_head" };
const categories = { scoring_format: "h2h-categories" };

test("a league with no saved order uses its format's default", () => {
  expect(activeTiebreakers(null, points)).toEqual(DEFAULT_TIEBREAKERS);
  expect(activeTiebreakers(undefined)).toEqual(DEFAULT_TIEBREAKERS);
  expect(activeTiebreakers(null, categories)).toEqual(DEFAULT_CATEGORY_TIEBREAKERS);
});

test("a saved order, including an empty one, is kept", () => {
  expect(activeTiebreakers([], points)).toEqual([]);
  expect(activeTiebreakers(["points_for", "division_wins"], points)).toEqual(["points_for", "division_wins"]);
  expect(activeTiebreakers(["points_for", "category_wins"], categories)).toEqual(["points_for", "category_wins"]);
});

test("an order that does not fit the format falls back to the default", () => {
  expect(activeTiebreakers(["points_for", "bogus"], points)).toEqual(DEFAULT_TIEBREAKERS);
  expect(activeTiebreakers(["head_to_head_wins"], categories)).toEqual(DEFAULT_CATEGORY_TIEBREAKERS);   // left over after switching format
  expect(activeTiebreakers(["points_for", "points_for"], points)).toEqual(DEFAULT_TIEBREAKERS);
});

test("category leagues are offered categories-won rules, points leagues are not", () => {
  expect(optionsFor(categories)).toBe(CATEGORY_OPTIONS);
  expect(optionsFor(points)).toBe(POINTS_OPTIONS);
  expect(CATEGORY_OPTIONS.map((o) => o.id)).toEqual(expect.arrayContaining(["category_wins", "head_to_head_category_wins", "division_category_wins", "conference_category_wins", "points_for"]));
  expect(POINTS_OPTIONS.map((o) => o.id)).not.toContain("category_wins");
  expect(defaultsFor(categories).every((id) => CATEGORY_OPTIONS.some((o) => o.id === id))).toBe(true);
  expect(defaultsFor(points).every((id) => POINTS_OPTIONS.some((o) => o.id === id))).toBe(true);
});

test("move shifts a rule one place and stops at the ends", () => {
  expect(move(["a", "b", "c"], 1, -1)).toEqual(["b", "a", "c"]);
  expect(move(["a", "b", "c"], 1, 1)).toEqual(["a", "c", "b"]);
  expect(move(["a", "b", "c"], 0, -1)).toEqual(["a", "b", "c"]);
  expect(move(["a", "b", "c"], 2, 1)).toEqual(["a", "b", "c"]);
  expect(sameOrder(["a", "b"], ["a", "b"])).toBe(true);
  expect(sameOrder(["a", "b"], ["b", "a"])).toBe(false);
});

test("each-category leagues get the category tiebreaker options", () => {
  expect(isCategoryLeague({ scoring_format: "h2h-each" })).toBe(true);
});

test("standings basis comes from the scoring format", () => {
  expect(standingsBasis({ scoring_format: "h2h-each" })).toBe("category_record");
  expect(standingsBasis({ scoring_format: "h2h-categories" })).toBe("matchup_record");
});

test("standings points default to 2-1-0 and honour the league's own values", () => {
  expect(standingsPointsRule(undefined)).toEqual({ win: 2, tie: 1, loss: 0 });
  expect(standingsPointsRule({ standings_points: { win: 3 } })).toEqual({ win: 3, tie: 1, loss: 0 });
});

test("playoff tiebreakers offer the regular-season rules plus higher seed, defaulting to higher seed", () => {
  const ids = (league: any) => playoffOptionsFor(league).map((o) => o.id);
  expect(ids({ scoring_format: "h2h-points" })).toEqual(["higher_seed", "head_to_head_wins", "division_wins", "conference_wins", "points_for", "head_to_head_points"]);
  expect(ids({ scoring_format: "h2h-each" })[0]).toBe("higher_seed");
  expect(ids({ scoring_format: "h2h-each" })).toContain("category_wins");
  expect(activeTiebreakers(undefined, { scoring_format: "h2h-each" }, true)).toEqual(["higher_seed"]);
  expect(activeTiebreakers(["points_for", "higher_seed"], { scoring_format: "h2h-each" }, true)).toEqual(["points_for", "higher_seed"]);
  expect(activeTiebreakers(["division_wins"], { scoring_format: "h2h-each" }, true)).toEqual(["higher_seed"]);   // wrong format
});
