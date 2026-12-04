import { DEFAULT_TIEBREAKERS, TIEBREAKER_OPTIONS, activeTiebreakers, move, sameOrder } from "../tiebreakers";

test("a league with no saved order uses the default", () => {
  expect(activeTiebreakers(null)).toEqual(DEFAULT_TIEBREAKERS);
  expect(activeTiebreakers(undefined)).toEqual(DEFAULT_TIEBREAKERS);
});

test("a saved order, including an empty one, is kept; unknown or repeated rules are dropped", () => {
  expect(activeTiebreakers([])).toEqual([]);
  expect(activeTiebreakers(["points_for", "division_wins"])).toEqual(["points_for", "division_wins"]);
  expect(activeTiebreakers(["points_for", "bogus", "points_for"])).toEqual(["points_for"]);
});

test("every default rule is an offered option", () => {
  const ids = TIEBREAKER_OPTIONS.map((o) => o.id);
  expect(DEFAULT_TIEBREAKERS.every((id) => ids.includes(id))).toBe(true);
});

test("move shifts a rule one place and stops at the ends", () => {
  expect(move(["a", "b", "c"], 1, -1)).toEqual(["b", "a", "c"]);
  expect(move(["a", "b", "c"], 1, 1)).toEqual(["a", "c", "b"]);
  expect(move(["a", "b", "c"], 0, -1)).toEqual(["a", "b", "c"]);
  expect(move(["a", "b", "c"], 2, 1)).toEqual(["a", "b", "c"]);
  expect(sameOrder(["a", "b"], ["a", "b"])).toBe(true);
  expect(sameOrder(["a", "b"], ["b", "a"])).toBe(false);
});
