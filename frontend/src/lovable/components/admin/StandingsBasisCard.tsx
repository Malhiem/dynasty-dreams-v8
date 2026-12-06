import { useState } from "react";
import { toast } from "sonner";
import api from "@/lib/api";
import { useActiveLeague } from "@/hooks/use-active-league";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ListOrdered } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { isCategoryLeague, standingsBasis, standingsPointsRule, STANDINGS_BASES } from "./tiebreakers";

/** League Administration: what a category league's standings are ranked on first. Category leagues only. */
export default function StandingsBasisCard() {
  const { league, reloadMyLeagues } = useActiveLeague();
  const [saving, setSaving] = useState(false);
  const saved = standingsPointsRule(league);
  const [pts, setPts] = useState<Record<string, string>>({});
  const shown = (k: "win" | "tie" | "loss") => pts[k] ?? String(saved[k]);
  const parsed = (k: "win" | "tie" | "loss") => Number(shown(k));
  const valid = (["win", "tie", "loss"] as const).every((k) => shown(k) !== "" && parsed(k) >= 0 && parsed(k) <= 10);
  const changedPts = (["win", "tie", "loss"] as const).some((k) => parsed(k) !== saved[k]);
  if (!isCategoryLeague(league)) return null;
  const current = standingsBasis(league);

  const choose = async (value: string) => {
    if (value === current || saving) return;
    setSaving(true);
    try {
      await api.put(`/leagues/${league.id}`, { standings_basis: value });
      toast.success("Standings basis saved");
      reloadMyLeagues?.();
    } catch (e: any) {
      toast.error(e?.response?.data?.detail?.[0]?.msg || e?.response?.data?.detail || "Could not save the standings basis");
    } finally {
      setSaving(false);
    }
  };

  const savePoints = async () => {
    setSaving(true);
    try {
      await api.put(`/leagues/${league.id}`, { standings_points: { win: parsed("win"), tie: parsed("tie"), loss: parsed("loss") } });
      toast.success("Standings points saved");
      setPts({});
      reloadMyLeagues?.();
    } catch (e: any) {
      toast.error(e?.response?.data?.detail?.[0]?.msg || e?.response?.data?.detail || "Could not save the standings points");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card className="bg-card border-border" data-testid="standings-basis-card">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg"><ListOrdered className="h-5 w-5 text-accent" />Standings are ranked on</CardTitle>
        <p className="text-sm text-muted-foreground">Which record the standings points are counted from; the tiebreakers below then separate teams that are level.</p>
      </CardHeader>
      <CardContent className="space-y-2" role="radiogroup" aria-label="Standings basis">
        {STANDINGS_BASES.map((o) => (
          <button key={o.id} type="button" role="radio" aria-checked={current === o.id} disabled={saving}
                  data-testid={`standings-basis-${o.id}`} onClick={() => choose(o.id)}
                  className={`w-full text-left rounded-lg border p-3 ${current === o.id ? "border-accent bg-accent/10" : "border-border"}`}>
            <p className="text-sm font-medium">{o.label}</p>
            <p className="text-xs text-muted-foreground">{o.hint}</p>
          </button>
        ))}
        <div className="pt-2" data-testid="standings-points">
          <p className="text-sm font-medium">Standings points</p>
          <p className="text-xs text-muted-foreground mb-2">Teams are ranked on these points, from the record chosen above. Default: 2 for a win, 1 for a tie, 0 for a loss.</p>
          <div className="flex flex-wrap items-end gap-3">
            {([["win", "Win"], ["tie", "Tie"], ["loss", "Loss"]] as const).map(([k, label]) => (
              <label key={k} className="text-xs text-muted-foreground">{label}
                <Input type="number" min={0} max={10} step="0.5" className="w-20 mt-1" value={shown(k)} data-testid={`standings-points-${k}`}
                       onChange={(e) => setPts({ ...pts, [k]: e.target.value })} />
              </label>
            ))}
            <Button variant="outline" disabled={!changedPts || !valid || saving} onClick={savePoints} data-testid="standings-points-save">Save</Button>
            <Button variant="ghost" disabled={saving || (saved.win === 2 && saved.tie === 1 && saved.loss === 0 && !changedPts)}
                    onClick={() => setPts({ win: "2", tie: "1", loss: "0" })} data-testid="standings-points-reset">Reset to 2-1-0</Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
