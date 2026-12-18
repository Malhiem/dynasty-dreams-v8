import { TROPHIES, togglesToSave, trophyOn } from "../trophies";

test("a trophy is on unless it was switched off", () => {
  expect(trophyOn(undefined, "champion")).toBe(true);
  expect(trophyOn({}, "runner_up")).toBe(true);
  expect(trophyOn({ runner_up: false }, "runner_up")).toBe(false);
  expect(trophyOn({ runner_up: false }, "champion")).toBe(true);
});

test("only switched-off trophies are saved, so new trophies default to on", () => {
  expect(togglesToSave({ runner_up: false, champion: true })).toEqual({ runner_up: false });
  expect(togglesToSave({})).toEqual({});
});

test("the playoff trophies are offered", () => {
  const ids = TROPHIES.map((t) => t.id);
  expect(ids).toEqual(expect.arrayContaining(["champion", "runner_up", "consolation_winner", "season_mvp", "playoff_mvp"]));
  expect(new Set(ids).size).toBe(ids.length);
});
