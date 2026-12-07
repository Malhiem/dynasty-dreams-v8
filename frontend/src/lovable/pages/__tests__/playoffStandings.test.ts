import { stageRecord } from "../PlayoffStandings";
import { showValue } from "../admin/components/settingsHistory";

test("playoff records read W-L, with ties only when there are some", () => {
  expect(stageRecord({ wins: 2, losses: 1, ties: 0, points_for: 0, points_against: 0 })).toBe("2-1");
  expect(stageRecord({ wins: 1, losses: 1, ties: 1, points_for: 0, points_against: 0 })).toBe("1-1-1");
});

test("the settings history shows an unset previous value plainly", () => {
  expect(showValue(null)).toBe("not set");
  expect(showValue({ win: 2 })).toBe('{"win":2}');
  expect(showValue("h2h-each")).toBe("h2h-each");
});
