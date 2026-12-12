import { useCallback, useEffect, useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { MinorEligibleBadge } from "@/lovable/components/MinorEligibleBadge";
import { Figures, Line, Totals, Window, WINDOW_LABEL } from "./TradeFigures";

type Section = "bench" | "ir" | "minors";
const LABEL: Record<Section, string> = { bench: "Bench", ir: "IR", minors: "Minors" };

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
  incoming_picks: { label: string }[];
  outgoing_picks: { label: string }[];
  retention_problem: string | null;
  legal: boolean;
  reasons: { code: string; label: string; detail: string }[];
}

/**
 * While a trade is processing, the receiving owner chooses Bench / IR / Minors for each incoming player and sees
 * whether the roster will be legal after the trade. Renders nothing for anyone who isn't a receiving owner.
 */
export function IncomingRosterCard({ tradeId }: { tradeId: string }) {
  const [data, setData] = useState<Preview | null>(null);
  const [saving, setSaving] = useState("");
  const [win, setWin] = useState<Window>("season");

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
        {data.retention_problem && (
          <div className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-300" role="alert" data-testid="retention-problem">
            Salary retention: {data.retention_problem}
          </div>
        )}
        <div className="flex gap-1.5" role="group" aria-label="Stat window" data-testid="window-toggle">
          {(Object.keys(WINDOW_LABEL) as Window[]).map((w) => (
            <Button key={w} size="sm" variant={win === w ? "default" : "outline"} onClick={() => setWin(w)} data-testid={`window-${w}`}>
              {WINDOW_LABEL[w]}
            </Button>
          ))}
        </div>
        <div className="flex flex-wrap gap-4 rounded-md bg-white/5 p-3" data-testid="trade-totals">
          <Totals label="You receive" rows={data.incoming} cap={data.cap_enabled} window={win} picks={data.incoming_picks || []} capKey="cap_charge" />
          <Totals label="You send" rows={data.outgoing} cap={data.cap_enabled} window={win} picks={data.outgoing_picks || []} capKey="cap_relief" />
        </div>
        {data.incoming.map((row) => (
          <div key={row.player_id} className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-white/5 p-3" data-testid={`incoming-row-${row.player_id}`}>
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 text-sm font-medium text-white">{row.name} <span className="text-xs text-[#A1A1AA]">{row.position}</span><MinorEligibleBadge eligible={row.line?.minor_eligible} /></div>
              {row.line && <Figures line={row.line} cap={data.cap_enabled} window={win} />}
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
                <div className="flex items-center gap-1.5 text-sm font-medium text-white">{o.name} <span className="text-xs text-[#A1A1AA]">{o.line.position}</span><MinorEligibleBadge eligible={o.line.minor_eligible} /></div>
                <Figures line={o.line} cap={data.cap_enabled} window={win} />
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
