import { windowLabel } from "./ownership-window";

export interface OwnershipMeta { window?: string; baseline_date?: string | null; earliest_date?: string | null }
export interface OwnershipEntry {
  global_pct?: number | null; league_pct?: number | null; global_change?: number | null;
  /** The window's details, attached by useOwnership. */
  change_meta?: OwnershipMeta;
}

/** "+7.5", "−5.0" or "0.0": a change in percentage points. */
export function formatChange(points: number): string {
  const rounded = Math.round(points * 10) / 10;
  if (rounded === 0) return "0.0";
  return `${rounded > 0 ? "+" : "−"}${Math.abs(rounded).toFixed(1)}`;
}

export type Direction = "up" | "down" | "flat" | "none";
export function directionOf(points: number | null | undefined): Direction {
  if (points == null || Number.isNaN(points)) return "none";
  const r = Math.round(points * 10) / 10;
  return r > 0 ? "up" : r < 0 ? "down" : "flat";
}

const day = (iso: string) => new Date(`${iso}T12:00:00Z`).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

/** What the hover text says: the figures when there is a change, or why there is not one yet. */
export function describeChange(entry: OwnershipEntry | undefined, meta: OwnershipMeta | undefined, window: string): string {
  const label = windowLabel(window).toLowerCase();
  if (entry?.global_change == null) {
    if (meta?.earliest_date) {
      return window === "season"
        ? `No change yet for the season: we only started tracking on ${day(meta.earliest_date)}.`
        : `Not enough history for ${label} yet: we started tracking on ${day(meta.earliest_date)}.`;
    }
    return "No ownership history yet.";
  }
  const pct = entry.global_pct != null ? `${entry.global_pct}% owned across DynaStats, ` : "";
  const dir = directionOf(entry.global_change);
  const move = dir === "flat" ? "unchanged" : `${dir === "up" ? "up" : "down"} ${Math.abs(Math.round(entry.global_change * 10) / 10).toFixed(1)} points`;
  const since = meta?.baseline_date ? ` since ${day(meta.baseline_date)}` : "";
  return `${pct}${move} over ${window === "season" ? "the season" : label}${since}.`;
}
