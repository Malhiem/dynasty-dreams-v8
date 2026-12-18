/** Evaluation figures for a player in a trade: the league's scored stats, FP, FP/G and cap hit, for a chosen window. */
export type Window = "season" | "l30" | "l7";
export const WINDOW_LABEL: Record<Window, string> = { season: "Season", l30: "Last 30 days", l7: "Last 7 days" };

export interface Scored { key: string; abbr: string; label: string; value: number | null }
interface WindowLine { games_played: number; fantasy_points: number; fp_per_game: number; scored: Scored[] }
export interface Line {
  position: string;
  age?: number | null;
  birth_date?: string | null;
  fantasy_points: number;
  fp_per_game: number;
  games_played: number;
  cap_hit?: number;
  retained_by_sender?: number;   // the sending team keeps this much of the incoming player's cap hit
  cap_charge?: number;           // what the incoming player costs you after that retention
  retained_by_me?: number;       // you keep this much of an outgoing player's cap hit
  cap_relief?: number;           // what leaves your cap after that retention
  minor_eligible?: boolean;      // prospect / minors-eligible under the league's rules: the Sprout badge used on rosters
  scored: Scored[];
  windows?: { l30?: WindowLine | null; l7?: WindowLine | null };
}

export const money = (n?: number) => (n ? `$${(n / 1_000_000).toFixed(2)}M` : "-");

/** The line's figures for the window; null when the player has no games in it. */
export function inWindow(l: Line, w: Window): WindowLine | null {
  if (w === "season") return { games_played: l.games_played, fantasy_points: l.fantasy_points, fp_per_game: l.fp_per_game, scored: l.scored };
  return l.windows?.[w] ?? null;
}

const fmt = (s: Scored) => (s.value == null ? "—" : Number.isInteger(s.value) ? String(s.value) : s.value.toFixed(s.key === "save_pct" ? 3 : 2));

export function Figures({ line, cap, window }: { line: Line; cap: boolean; window: Window }) {
  const w = inWindow(line, window);
  return (
    <div className="text-xs text-[#A1A1AA] tabular-nums" data-testid="player-figures">
      <div data-testid="player-age" title={line.birth_date ? `Born ${line.birth_date}` : "Date of birth not on record"}>
        Age <span className="text-white">{line.age ?? "—"}</span>
      </div>
      {w ? (
        <>
          <div data-testid="scored-stats">
            {w.scored.map((s, i) => (
              <span key={s.key} title={s.value == null ? `${s.label}: not tracked for this player` : s.label}>
                {i > 0 && " · "}{fmt(s)} {s.abbr}
              </span>
            ))}
            {w.scored.length > 0 && " · "}{w.games_played} GP
          </div>
          <div>
            <span className="text-white">{w.fantasy_points} FP</span> · {w.fp_per_game} FP/G
          </div>
        </>
      ) : (
        <div data-testid="no-games">No games in {WINDOW_LABEL[window].toLowerCase()}</div>
      )}
      {cap && (
        <div data-testid="cap-line">
          cap hit <span className="text-white">{money(line.cap_hit)}</span>
          {!!line.retained_by_sender && <> · {money(line.retained_by_sender)} retained by sender → counts <span className="text-white">{money(line.cap_charge)}</span></>}
          {!!line.retained_by_me && <> · you keep {money(line.retained_by_me)} → leaves your cap <span className="text-white">{money(line.cap_relief)}</span></>}
        </div>
      )}
    </div>
  );
}

type Rated = { line: Line | null };
const total = (rows: Rated[], w: Window) => rows.reduce((t, r) => t + (r.line ? inWindow(r.line, w)?.fantasy_points ?? 0 : 0), 0);

export function Totals({ label, rows, cap, window, picks, capKey }: {
  label: string; rows: Rated[]; cap: boolean; window: Window; picks: { label: string }[]; capKey: "cap_charge" | "cap_relief";
}) {
  const ages = rows.map((r) => r.line?.age).filter((a): a is number => typeof a === "number");
  const avgAge = ages.length ? (ages.reduce((t, a) => t + a, 0) / ages.length).toFixed(1) : null;
  const capTotal = rows.reduce((t, r) => t + (r.line ? r.line[capKey] ?? r.line.cap_hit ?? 0 : 0), 0);
  return (
    <div className="flex-1 min-w-[10rem]">
      <div className="text-[10px] uppercase tracking-wider text-[#A1A1AA]">{label}</div>
      <div className="text-sm text-white tabular-nums">
        {total(rows, window).toFixed(1)} FP
        {cap && <> · {money(capTotal)} cap</>}
        {avgAge && <span data-testid="avg-age"> · avg age {avgAge}</span>}
      </div>
      {picks.length > 0 && <div className="text-xs text-[#A1A1AA]" data-testid="trade-picks">+ {picks.map((p) => p.label).join(", ")}</div>}
    </div>
  );
}
