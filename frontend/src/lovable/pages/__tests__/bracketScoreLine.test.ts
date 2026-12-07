import { bracketScoreLine } from "../bracketScore";

test("category leagues show categories won, other leagues the points", () => {
  expect(bracketScoreLine({ home_score: 310.5, away_score: 330, home_categories_won: 5, away_categories_won: 4 })).toBe("5 - 4 categories");
  expect(bracketScoreLine({ home_score: 310.5, away_score: 330 })).toBe("310.5 - 330");
});
