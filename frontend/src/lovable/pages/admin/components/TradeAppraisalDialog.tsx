/**
 * Admin: appraise a real trade for a dispute. Shows what each team sends and receives, valued with the trade
 * appraiser, and says plainly what could not be valued and that the values are as of today.
 *
 * Endpoint: GET /api/trade-analyzer/trades/{trade_id}   (admin tier)
 */
import { useEffect, useState } from "react";
import { Scale } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import api from "@/lib/api";

type Asset = { name?: string; position?: string; team?: string; label?: string; value: number; projected_ros_fpts?: number; round?: number; year?: number };
type Team = { role: string; team_id: string; team_name?: string; sends: { players: Asset[]; picks: Asset[] }; sends_value: number; receives_value: number; net: number; retained: { player_id: string; pct: number }[] };
type Appraisal = {
  trade: { id: string; league_name?: string; status?: string; submitted_at?: string; processed_at?: string };
  teams: Team[]; favored_team_id: string | null; fairness_pct: number; verdict: string; values_as_of: string;
  unvalued_assets: { kind?: string; player_id?: string; pick_id?: string }[]; notes: string[];
};

const when = (v?: string) => (v ? String(v).slice(0, 16).replace("T", " ") : "—");
const signed = (n: number) => `${n > 0 ? "+" : ""}${n.toFixed(1)}`;

function TeamColumn({ team, favored }: { team: Team; favored: boolean }) {
  const assets = [...team.sends.players.map((p) => ({ key: p.name, text: p.name, sub: [p.position, p.team].filter(Boolean).join(" · "), value: p.value, extra: p.projected_ros_fpts != null ? `${p.projected_ros_fpts} proj. ROS FPTS` : "" })),
                  ...team.sends.picks.map((p) => ({ key: p.label, text: p.label, sub: "Draft pick", value: p.value, extra: "" }))];
  return (
    <div className="rounded-lg border border-border p-3 space-y-2" data-testid={`appraisal-team-${team.role}`}>
      <div className="flex items-center justify-between gap-2">
        <div>
          <p className="text-sm font-semibold">{team.team_name || team.team_id}</p>
          <p className="text-[10px] uppercase tracking-wider text-muted-foreground">{team.role} sends</p>
        </div>
        <span className={`rounded-md px-2 py-0.5 text-xs font-mono border ${favored ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40" : "border-border text-muted-foreground"}`} data-testid={`appraisal-net-${team.role}`}>
          net {signed(team.net)}
        </span>
      </div>
      <ul className="space-y-1">
        {assets.length === 0 && <li className="text-xs text-muted-foreground">Nothing valued</li>}
        {assets.map((a, i) => (
          <li key={`${a.key}-${i}`} className="flex items-baseline justify-between gap-2 text-xs">
            <span>{a.text} <span className="text-muted-foreground">{a.sub}{a.extra ? ` · ${a.extra}` : ""}</span></span>
            <span className="font-mono tabular-nums">{a.value.toFixed(1)}</span>
          </li>
        ))}
      </ul>
      {team.retained.length > 0 && <p className="text-[11px] text-amber-300">Retains salary on {team.retained.length} player{team.retained.length > 1 ? "s" : ""} ({team.retained.map((r) => `${r.pct}%`).join(", ")}), not valued</p>}
      <p className="text-xs text-muted-foreground border-t border-border pt-2">
        sends <span className="font-mono">{team.sends_value.toFixed(1)}</span> · receives <span className="font-mono">{team.receives_value.toFixed(1)}</span>
      </p>
    </div>
  );
}

export function TradeAppraisalDialog({ tradeId, onClose }: { tradeId: string | null; onClose: () => void }) {
  const [data, setData] = useState<Appraisal | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    setData(null);
    setError("");
    if (!tradeId) return;
    let live = true;
    api.get(`/trade-analyzer/trades/${tradeId}`)
      .then((r) => live && setData(r.data))
      .catch((e) => live && setError(e?.response?.data?.detail || "Could not appraise this trade"));
    return () => { live = false; };
  }, [tradeId]);
  const favored = data?.teams.find((t) => t.team_id === data.favored_team_id);
  return (
    <Dialog open={!!tradeId} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-3xl" data-testid="trade-appraisal-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Scale className="h-4 w-4" /> Trade appraisal</DialogTitle>
          <DialogDescription>
            {data ? `${data.trade.league_name || data.trade.id} · ${data.trade.status || "unknown status"} · proposed ${when(data.trade.submitted_at)}${data.trade.processed_at ? ` · processed ${when(data.trade.processed_at)}` : ""}` : "Internal tool for trade disputes"}
          </DialogDescription>
        </DialogHeader>
        {error && <p className="text-sm text-rose-300" data-testid="appraisal-error">{error}</p>}
        {!data && !error && <p className="text-sm text-muted-foreground">Appraising…</p>}
        {data && (
          <div className="space-y-3">
            <p className="text-sm" data-testid="appraisal-verdict">
              <span className="font-semibold">{data.verdict}</span> · {data.fairness_pct}% balanced ·{" "}
              {favored ? <>favours <span className="font-semibold">{favored.team_name || favored.team_id}</span></> : "no side ahead"}
            </p>
            <div className="grid gap-3 md:grid-cols-2">
              {data.teams.map((t) => <TeamColumn key={t.role} team={t} favored={t.team_id === data.favored_team_id} />)}
            </div>
            {data.unvalued_assets.length > 0 && (
              <p className="text-xs text-amber-300" data-testid="appraisal-unvalued">
                {data.unvalued_assets.length} asset{data.unvalued_assets.length > 1 ? "s" : ""} could not be valued (missing player or pick details), so these totals leave them out.
              </p>
            )}
            <ul className="text-[11px] text-muted-foreground list-disc pl-4 space-y-0.5">
              {data.notes.map((n) => <li key={n}>{n}</li>)}
              <li>Valued {when(data.values_as_of)} UTC.</li>
            </ul>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
