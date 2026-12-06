import { useState } from "react";
import { toast } from "sonner";
import api from "@/lib/api";
import { useActiveLeague } from "@/hooks/use-active-league";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ListOrdered } from "lucide-react";
import { isCategoryLeague, standingsBasis, STANDINGS_BASES } from "./tiebreakers";

/** League Administration: what a category league's standings are ranked on first. Category leagues only. */
export default function StandingsBasisCard() {
  const { league, reloadMyLeagues } = useActiveLeague();
  const [saving, setSaving] = useState(false);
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

  return (
    <Card className="bg-card border-border" data-testid="standings-basis-card">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg"><ListOrdered className="h-5 w-5 text-accent" />Standings are ranked on</CardTitle>
        <p className="text-sm text-muted-foreground">Chosen first; the tiebreakers below then separate teams that are level.</p>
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
      </CardContent>
    </Card>
  );
}
