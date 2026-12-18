import { scoringFamily, usesPointValues } from "../scoringFamily";
import { trophiesFor } from "../trophies";

test("scoring formats map to a points, categories or roto family", () => {
  expect(scoringFamily({ scoring_format: "h2h-points" })).toBe("points");
  expect(scoringFamily({ scoring_format: "points" })).toBe("points");
  expect(scoringFamily({ scoring_format: "h2h-categories" })).toBe("categories");
  expect(scoringFamily({ scoring_format: "h2h-each" })).toBe("categories");
  expect(scoringFamily({ scoring_format: "rotisserie" })).toBe("roto");
  expect(scoringFamily(undefined)).toBe("points");
});

test("point values only apply to points leagues", () => {
  expect(usesPointValues("points")).toBe(true);
  expect(usesPointValues("categories")).toBe(false);
  expect(usesPointValues("roto")).toBe(false);
});

test("category leagues judge awards on categories and have no playoff MVP", () => {
  const ids = (f: any) => trophiesFor(f).map((t) => t.id);
  expect(ids("points")).toContain("playoff_mvp");
  expect(ids("categories")).not.toContain("playoff_mvp");
  const pres = (f: any) => trophiesFor(f).find((t) => t.id === "presidents_trophy")!.hint;
  expect(pres("points")).toMatch(/points scored/);
  expect(pres("categories")).toMatch(/categories won/);
  expect(trophiesFor("categories").find((t) => t.id === "season_mvp")!.hint).toMatch(/categories/);
});

test("category winners are a category-league trophy only", () => {
  expect(trophiesFor("categories").map((t) => t.id)).toContain("category_winners");
  expect(trophiesFor("roto").map((t) => t.id)).toContain("category_winners");
  expect(trophiesFor("points").map((t) => t.id)).not.toContain("category_winners");
});
