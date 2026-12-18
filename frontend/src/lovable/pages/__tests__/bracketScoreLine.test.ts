import { bracketScoreLine } from "../bracketScore";

test("category leagues show categories won, other leagues the points", () => {
  expect(bracketScoreLine({ home_score: 310.5, away_score: 330, home_categories_won: 5, away_categories_won: 4 })).toBe("5 - 4 categories");
  expect(bracketScoreLine({ home_score: 310.5, away_score: 330 })).toBe("310.5 - 330");
});

test("a tied category matchup says it went to the tiebreakers", () => {
  expect(bracketScoreLine({ home_score: 1, away_score: 2, home_categories_won: 4, away_categories_won: 4, decided_by_tiebreaker: true }))
    .toBe("4 - 4 categories · decided by tiebreaker");
});
