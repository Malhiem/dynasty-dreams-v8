import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";

type Section = "bench" | "ir" | "minors";
const LABEL: Record<Section, string> = { bench: "Bench", ir: "IR", minors: "Minors" };

interface Line {
  position: string;
  fantasy_points: number;
  fp_per_game: number;
  games_played: number;
  cap_hit?: number;
  stats: Record<string, number>;
}
interface Row {
  player_id: string;
  line: Line | null;
  name: string;
  position?: string;
  injury_status?: string | null;
  preset: Section;
  options: Record<Section, { eligible: boolean; reason: string | null }>;
  preset_invalid: boolean;
  invalid_reason: string | null;
}
interface Preview {
  incoming: Row[];
  outgoing: { player_id: string; name: string; line: Line }[];
  cap_enabled: boolean;
  legal: boolean;
  reasons: { code: string; label: string; detail: string }[];
}

const money = (n?: number) => (n ? `$${(n / 1_000_000).toFixed(2)}M` : "-");

/** Season stat line: skaters G-A-P +/- SOG, goalies W, GAA, SV%, SO. */
function statLine(l: Line): string {
  const s = l.stats || {};
  if (l.position === "G") {
    return `${s.wins ?? 0} W · ${(s.goals_against_avg ?? 0).toFixed(2)} GAA · ${(s.save_pct ?? 0).toFixed(3)} SV% · ${s.shutouts ?? 0} SO`;
  }
  const pm = s.plus_minus ?? 0;
  return `${s.goals ?? 0}G ${s.assists ?? 0}A ${s.points ?? 0}P · ${pm > 0 ? "+" : ""}${pm} · ${s.shots ?? 0} SOG`;
}

function Figures({ line, cap }: { line: Line; cap: boolean }) {
  return (
    <div className="text-xs text-[#A1A1AA] tabular-nums" data-testid="player-figures">
      <div>{statLine(line)} · {line.games_played} GP</div>
      <div>
        <span className="text-white">{line.fantasy_points} FP</span> · {line.fp_per_game} FP/G
        {cap && <> · cap hit <span className="text-white">{money(line.cap_hit)}</span></>}
      </div>
    </div>
  );
}

const sum = (rows: { line: Line | null }[], pick: (l: Line) => number) => rows.reduce((t, r) => t + (r.line ? pick(r.line) : 0), 0);

function Totals({ label, rows, cap }: { label: string; rows: { line: Line | null }[]; cap: boolean }) {
  return (
    <div className="flex-1 min-w-[10rem]">
      <div className="text-[10px] uppercase tracking-wider text-[#A1A1AA]">{label}</div>
      <div className="text-sm text-white tabular-nums">
        {sum(rows, (l) => l.fantasy_points).toFixed(1)} FP
        {cap && <> · {money(sum(rows, (l) => l.cap_hit || 0))}</>}
      </div>
    </div>
  );
}

/**
 * While a trade is processing, the receiving owner chooses Bench / IR / Minors for each incoming player and sees
 * whether the roster will be legal after the trade. Renders nothing for anyone who isn't a receiving owner.
 */
export function IncomingRosterCard({ tradeId }: { tradeId: string }) {
  const [data, setData] = useState<Preview | null>(null);
  const [saving, setSaving] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await api.get(`/trades/${tradeId}/incoming-roster`);
      setData(res.data);
    } catch {
      setData(null);
    }
  }, [tradeId]);
  useEffect(() => { load(); }, [load]);

  if (!data || data.incoming.length === 0) return null;

  const choose = async (row: Row, section: Section) => {
    const presets = Object.fromEntries(
      data.incoming.map((r) => [r.player_id, r.player_id === row.player_id ? section : r.preset]),
    );
    setSaving(row.player_id);
    try {
      const res = await api.put(`/trades/${tradeId}/incoming-roster`, { presets });
      setData(res.data);
    } catch (e: any) {
      toast.error(`Couldn't place ${row.name}`, { description: e?.response?.data?.detail || e?.message });
    } finally {
      setSaving("");
    }
  };

  return (
    <Card className="bg-card border-border" data-testid="incoming-roster-card">
      <CardHeader>
        <CardTitle className="text-base">Set up your incoming players</CardTitle>
        <CardDescription>
          Choose where each player goes when the trade processes. If a choice stops being valid by then (a player heals or
          leaves the minors), he goes to your Bench and you get a notification.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {!data.legal && (
          <div className="rounded-md border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300" role="alert" data-testid="illegal-roster-banner">
            <div className="flex items-center gap-2 font-semibold"><AlertTriangle className="h-4 w-4" /> Your roster will be illegal after this trade</div>
            <ul className="mt-1 list-disc pl-6 space-y-0.5">
              {data.reasons.map((r, i) => <li key={`${r.code}-${i}`} data-testid={`illegal-reason-${r.code}`}>{r.label}: {r.detail}</li>)}
            </ul>
          </div>
        )}
        <div className="flex flex-wrap gap-4 rounded-md bg-white/5 p-3" data-testid="trade-totals">
          <Totals label="You receive" rows={data.incoming} cap={data.cap_enabled} />
          <Totals label="You send" rows={data.outgoing} cap={data.cap_enabled} />
        </div>
        {data.incoming.map((row) => (
          <div key={row.player_id} className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-white/5 p-3" data-testid={`incoming-row-${row.player_id}`}>
            <div className="min-w-0">
              <div className="text-sm font-medium text-white">{row.name} <span className="text-xs text-[#A1A1AA]">{row.position}</span></div>
              {row.line && <Figures line={row.line} cap={data.cap_enabled} />}
              {row.injury_status && <Badge className="mt-1 bg-amber-500/20 text-amber-300 border-0">{row.injury_status}</Badge>}
              {row.preset_invalid && (
                <div className="mt-1 text-xs text-amber-300" data-testid={`preset-invalid-${row.player_id}`}>
                  Your earlier choice is no longer valid ({row.invalid_reason}). He will go to the Bench.
                </div>
              )}
            </div>
            <div className="flex items-center gap-1.5">
              {saving === row.player_id && <Loader2 className="h-4 w-4 animate-spin text-[#A1A1AA]" />}
              {(Object.keys(LABEL) as Section[]).map((section) => {
                const opt = row.options[section];
                return (
                  <Button
                    key={section}
                    size="sm"
                    variant={row.preset === section ? "default" : "outline"}
                    disabled={!opt.eligible || saving !== ""}
                    title={opt.eligible ? undefined : opt.reason || "Not eligible"}
                    onClick={() => choose(row, section)}
                    data-testid={`preset-${section}-${row.player_id}`}
                  >
                    {LABEL[section]}
                  </Button>
                );
              })}
            </div>
          </div>
        ))}
        {data.outgoing.length > 0 && (
          <div className="space-y-2 pt-1" data-testid="outgoing-players">
            <div className="text-xs uppercase tracking-wider text-[#A1A1AA] font-semibold">You are sending</div>
            {data.outgoing.map((o) => (
              <div key={o.player_id} className="rounded-md bg-white/5 p-3" data-testid={`outgoing-row-${o.player_id}`}>
                <div className="text-sm font-medium text-white">{o.name} <span className="text-xs text-[#A1A1AA]">{o.line.position}</span></div>
                <Figures line={o.line} cap={data.cap_enabled} />
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
