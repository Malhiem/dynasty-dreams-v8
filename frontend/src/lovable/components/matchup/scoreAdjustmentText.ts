// @ts-nocheck
// Plain-language lines for what the commissioner changed on a matchup, shared by
// the member notice and the commissioner dialog. Matches `intervention` from
// GET /matchups/... (see backend/services/matchup_rescore.py).

export const categoryLabel = (key: string) =>
  String(key || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

const signed = (n: number) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n)}`;

export function describeEntry(entry, homeName: string, awayName: string): string[] {
  const lines: string[] = [];
  if (entry?.home) lines.push(`${homeName} ${signed(entry.home)} pts`);
  if (entry?.away) lines.push(`${awayName} ${signed(entry.away)} pts`);
  const cat = entry?.category_adjustments;
  if (cat) {
    for (const [side, name] of [["home", homeName], ["away", awayName]]) {
      for (const [key, delta] of Object.entries(cat.stats?.[side] || {})) {
        if (delta) lines.push(`${categoryLabel(key)}: ${name} ${signed(Number(delta))}`);
      }
    }
    for (const [key, who] of Object.entries(cat.winners || {})) {
      lines.push(`${categoryLabel(key)}: awarded to ${who === "home" ? homeName : who === "away" ? awayName : "neither (tie)"}`);
    }
  }
  return lines.length ? lines : ["Adjustment removed"];
}

export function resultFor(home: number, away: number, homeName: string, awayName: string) {
  return home > away ? `${homeName} wins` : away > home ? `${awayName} wins` : "Tie";
}
