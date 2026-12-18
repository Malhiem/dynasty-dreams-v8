import type { ScoringFamily } from "./scoringFamily";

/** Trophies a league can switch on or off (mirrors backend services/trophies.py). A missing key means on. */
export const TROPHIES: { id: string; label: string; hint: string }[] = [
  { id: "champion", label: "Champion", hint: "Wins the championship final." },
  { id: "runner_up", label: "Runner-up", hint: "Loses the championship final." },
  { id: "consolation_winner", label: "Consolation bracket winner", hint: "Wins the consolation bracket." },
  { id: "presidents_trophy", label: "President's Trophy", hint: "Best regular season (most points scored)." },
  { id: "division_winners", label: "Division winners", hint: "First place in each division." },
  { id: "conference_winners", label: "Conference winners", hint: "Wins the conference final." },
  { id: "season_mvp", label: "Season MVP", hint: "Best skater of the regular season." },
  { id: "playoff_mvp", label: "Playoff MVP", hint: "Most fantasy points for a team across the playoff weeks." },
  { id: "best_goalie", label: "Best Goalie", hint: "Best goalie of the regular season." },
  { id: "best_defenseman", label: "Best Defenseman", hint: "Best defenseman of the regular season." },
  { id: "category_winners", label: "Category winners", hint: "One award per scoring category, to the team with the best season total in it." },
];

/** The trophies a league of this scoring family gives out, with hints that say what they are judged on. */
export function trophiesFor(family: ScoringFamily) {
  const byCategories = family !== "points";
  return TROPHIES.filter((t) => (byCategories ? t.id !== "playoff_mvp" : t.id !== "category_winners")).map((t) => {
    if (t.id === "presidents_trophy") {
      return { ...t, hint: byCategories ? "Best regular season (most categories won)." : t.hint };
    }
    if (byCategories && ["season_mvp", "best_goalie", "best_defenseman"].includes(t.id)) {
      return { ...t, hint: t.hint.replace("regular season.", "regular season, by how much of the league's scoring categories he supplies.") };
    }
    return t;
  });
}

export const trophyOn = (toggles: Record<string, boolean> | null | undefined, id: string) => toggles?.[id] !== false;

/** The toggles to save: only trophies that are off are written, so new trophies default to on. */
export const togglesToSave = (toggles: Record<string, boolean>) =>
  Object.fromEntries(Object.entries(toggles).filter(([, on]) => on === false));
