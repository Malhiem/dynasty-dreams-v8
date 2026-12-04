// @ts-nocheck
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { Loader2 } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import api from "@/lib/api";
import { categoryLabel, resultFor } from "./scoreAdjustmentText";

const num = (v) => (v === "" || v === "-" || Number.isNaN(Number(v)) ? 0 : Number(v));

/**
 * Commissioner override for a closed week. Points leagues: points added to each
 * side. Category leagues: stats added or taken off per side, and/or a category
 * awarded outright while the real stats stay on display. Submitting replaces the
 * previous adjustment; the reason is shown to every member.
 * Backed by POST /api/matchups/{id}/score-adjustment.
 */
export default function ScoreAdjustmentDialog({ open, onOpenChange, matchup, league, homeName, awayName, onChanged }) {
  const isCategories = league?.scoring_format === "h2h-categories" || (matchup?.category_results?.length > 0);
  const info = matchup?.intervention;
  const [home, setHome] = useState("0");
  const [away, setAway] = useState("0");
  const [stats, setStats] = useState({ home: {}, away: {} });
  const [winners, setWinners] = useState({});
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    setHome(String(info?.score_adjustments?.home || 0));
    setAway(String(info?.score_adjustments?.away || 0));
    setStats({ home: { ...(info?.category_adjustments?.stats?.home || {}) }, away: { ...(info?.category_adjustments?.stats?.away || {}) } });
    setWinners({ ...(info?.category_adjustments?.winners || {}) });
    setReason("");
  }, [open, matchup?.id, matchup?._id]);

  // The stored scores already include the current adjustment, so preview from the base.
  const preview = useMemo(() => {
    const baseHome = (matchup?.home_score || 0) - (info?.score_adjustments?.home || 0);
    const baseAway = (matchup?.away_score || 0) - (info?.score_adjustments?.away || 0);
    const h = +(baseHome + num(home)).toFixed(1), a = +(baseAway + num(away)).toFixed(1);
    return { h, a, text: resultFor(h, a, homeName, awayName) };
  }, [matchup, info, home, away, homeName, awayName]);

  const submit = async () => {
    setBusy(true);
    try {
      const body = isCategories
        ? {
            category_stat_adjustments: {
              home: Object.fromEntries(Object.entries(stats.home).map(([k, v]) => [k, num(v)]).filter(([, v]) => v)),
              away: Object.fromEntries(Object.entries(stats.away).map(([k, v]) => [k, num(v)]).filter(([, v]) => v)),
            },
            category_winners: Object.fromEntries(Object.entries(winners).filter(([, v]) => v)),
            reason: reason.trim(),
          }
        : { home_adjustment: num(home), away_adjustment: num(away), reason: reason.trim() };
      const { data } = await api.post(`/matchups/${matchup.id || matchup._id}/score-adjustment`, body);
      toast.success(data?.result_changed ? "Score adjusted — the result changed and both owners were notified" : "Score adjusted");
      onOpenChange(false);
      onChanged?.();
    } catch (e) {
      const d = e?.response?.data?.detail;
      toast.error(typeof d === "string" ? d : "Could not adjust the score");
    } finally {
      setBusy(false);
    }
  };

  const rows = matchup?.category_results || [];
  const canSubmit = reason.trim().length >= 3 && !busy;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="score-adjustment-dialog">
        <DialogHeader>
          <DialogTitle>Adjust score — {homeName} vs {awayName}</DialogTitle>
          <DialogDescription>
            Every member can see this adjustment and the reason you give. It replaces any earlier adjustment on this matchup and is kept
            through later NHL stat corrections. Records, ELO and the bracket are updated if the result changes.
          </DialogDescription>
        </DialogHeader>

        {!isCategories ? (
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              {[[homeName, home, setHome, matchup?.home_score, "home"], [awayName, away, setAway, matchup?.away_score, "away"]].map(([name, val, set, score, side]) => (
                <label key={side} className="space-y-1 text-xs">
                  <span className="font-medium">{name} <span className="text-muted-foreground">(now {Number(score ?? 0).toFixed(1)})</span></span>
                  <Input type="number" step="0.1" value={val} onChange={(e) => set(e.target.value)} data-testid={`adjust-${side}-points`} />
                </label>
              ))}
            </div>
            <p className="text-xs text-muted-foreground" data-testid="adjust-preview">
              Result after adjustment: <b>{preview.h} – {preview.a}</b> · {preview.text}
            </p>
          </div>
        ) : (
          <div className="max-h-72 space-y-1 overflow-y-auto" data-testid="adjust-categories">
            <div className="grid grid-cols-[1.2fr_repeat(2,0.9fr)_1.1fr] gap-2 text-[10px] uppercase text-muted-foreground">
              <span>Category</span><span>{homeName} ±</span><span>{awayName} ±</span><span>Award to</span>
            </div>
            {rows.map((r) => (
              <div key={r.category} className="grid grid-cols-[1.2fr_repeat(2,0.9fr)_1.1fr] items-center gap-2 text-xs">
                <span>{categoryLabel(r.category)}<span className="block text-[10px] text-muted-foreground">{r.home} – {r.away}</span></span>
                {["home", "away"].map((side) => (
                  <Input key={side} type="number" step="0.1" className="h-8 px-2" placeholder="0"
                    value={stats[side][r.category] ?? ""} data-testid={`adjust-${side}-${r.category}`}
                    onChange={(e) => setStats((s) => ({ ...s, [side]: { ...s[side], [r.category]: e.target.value } }))} />
                ))}
                <select className="h-8 rounded-md border border-input bg-background px-1 text-xs" value={winners[r.category] || ""}
                  data-testid={`award-${r.category}`} onChange={(e) => setWinners((w) => ({ ...w, [r.category]: e.target.value }))}>
                  <option value="">By stats</option>
                  <option value="home">{homeName}</option>
                  <option value="away">{awayName}</option>
                  <option value="tie">Neither (tie)</option>
                </select>
              </div>
            ))}
            <p className="pt-1 text-[11px] text-muted-foreground">
              Stat changes are added to what the team recorded. “Award to” gives the category to a team outright; the real stats stay visible.
            </p>
          </div>
        )}

        <Textarea value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} rows={3}
          placeholder="Reason (shown to the league), e.g. “Penalty: illegal lineup in Week 5”" data-testid="adjust-reason" />

        <DialogFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={busy}>Cancel</Button>
          <Button onClick={submit} disabled={!canSubmit} data-testid="adjust-submit">
            {busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Apply adjustment
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
