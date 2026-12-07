import { useState } from "react";
import { toast } from "sonner";
import api from "@/lib/api";
import { useActiveLeague } from "@/hooks/use-active-league";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ListOrdered } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import ConfirmLeagueChange from "./ConfirmLeagueChange";
import { isCategoryLeague, standingsBasis, standingsPointsRule } from "./tiebreakers";

/** League Administration: how a category league's standings are scored. The scoring format (League Setup) decides
 *  weekly win or loss vs categories won; this card shows it and sets the standings points. Category leagues only. */
export default function CategoryStandingsCard() {
  const { league, reloadMyLeagues } = useActiveLeague();
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const saved = standingsPointsRule(league);
  const [pts, setPts] = useState<Record<string, string>>({});
  const shown = (k: "win" | "tie" | "loss") => pts[k] ?? String(saved[k]);
  const parsed = (k: "win" | "tie" | "loss") => Number(shown(k));
  const valid = (["win", "tie", "loss"] as const).every((k) => shown(k) !== "" && parsed(k) >= 0 && parsed(k) <= 10);
  const changedPts = (["win", "tie", "loss"] as const).some((k) => parsed(k) !== saved[k]);
  if (!isCategoryLeague(league)) return null;
  const byCategories = standingsBasis(league) === "category_record";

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
        <CardTitle className="flex items-center gap-2 text-lg"><ListOrdered className="h-5 w-5 text-accent" />Category league standings</CardTitle>
        <p className="text-sm text-muted-foreground" data-testid="standings-format-summary">
          {byCategories
            ? "Categories won: every category counts toward a team's record (winning 5 of 9 adds 5-4 to its Cat. W-L-T)."
            : "Weekly win or loss: whoever wins more categories wins the week (winning 5 of 9 is one win)."}
          {" "}Change this with the scoring format in League Setup.
        </p>
      </CardHeader>
      <CardContent className="space-y-2">
        <div data-testid="standings-points">
          <p className="text-sm font-medium">Standings points</p>
          <p className="text-xs text-muted-foreground mb-2">
            Teams are ranked on these points, counted from {byCategories ? "categories won, lost and tied" : "weekly wins, losses and ties"}. Default: 2 for a win, 1 for a tie, 0 for a loss.
          </p>
          <div className="flex flex-wrap items-end gap-3">
            {([["win", "Win"], ["tie", "Tie"], ["loss", "Loss"]] as const).map(([k, label]) => (
              <label key={k} className="text-xs text-muted-foreground">{label}
                <Input type="number" min={0} max={10} step="0.5" className="w-20 mt-1" value={shown(k)} data-testid={`standings-points-${k}`}
                       onChange={(e) => setPts({ ...pts, [k]: e.target.value })} />
              </label>
            ))}
            <Button variant="outline" disabled={!changedPts || !valid || saving} onClick={() => setConfirming(true)} data-testid="standings-points-save">Save</Button>
            <Button variant="ghost" disabled={saving || (saved.win === 2 && saved.tie === 1 && saved.loss === 0 && !changedPts)}
                    onClick={() => setPts({ win: "2", tie: "1", loss: "0" })} data-testid="standings-points-reset">Reset to 2-1-0</Button>
          </div>
        </div>
      </CardContent>
      <ConfirmLeagueChange open={confirming} title="Change the standings points?"
        detail="Teams are ranked on these points, so the standings order can change."
        onCancel={() => setConfirming(false)} onConfirm={() => { setConfirming(false); savePoints(); }} />
    </Card>
  );
}
