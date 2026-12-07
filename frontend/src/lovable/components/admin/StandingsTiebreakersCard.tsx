import { useEffect, useState } from "react";
import { ArrowDown, ArrowUp, Loader2, RotateCcw, Save, Scale } from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import { useActiveLeague } from "@/hooks/use-active-league";
import { Button } from "@/components/ui/button";
import ConfirmLeagueChange from "./ConfirmLeagueChange";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { activeTiebreakers, defaultsFor, isCategoryLeague, move, optionsFor, sameOrder, standingsBasis } from "./tiebreakers";

/** League Administration: the order that breaks ties between teams level on wins. */
export default function StandingsTiebreakersCard() {
  const { league, reloadMyLeagues } = useActiveLeague();
  const options = optionsFor(league);
  const labelOf = (id: string) => options.find((o) => o.id === id)!;
  const saved = activeTiebreakers(league?.standings_tiebreakers, league);
  const [chosen, setOrder] = useState<string[]>(saved);
  // The league can load, or change format, after this mounts: never show a rule its format does not have.
  const order = chosen.filter((id) => options.some((o) => o.id === id));
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  useEffect(() => setOrder(activeTiebreakers(league?.standings_tiebreakers, league)), [league?.id, league?.standings_tiebreakers, league?.scoring_format]);

  const unused = options.filter((o) => !order.includes(o.id));
  const changed = !sameOrder(order, saved);

  const save = async () => {
    setSaving(true);
    try {
      await api.put(`/leagues/${league.id}`, { standings_tiebreakers: order });
      toast.success("Tiebreaker order saved");
      reloadMyLeagues?.();
    } catch (e: any) {
      toast.error(e?.response?.data?.detail?.[0]?.msg || e?.response?.data?.detail || "Could not save the tiebreaker order");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card className="bg-card border-border" data-testid="standings-tiebreakers-card">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg"><Scale className="h-5 w-5 text-accent" />Standings tiebreakers</CardTitle>
        <p className="text-sm text-muted-foreground">
          {isCategoryLeague(league) ? "Teams are ranked by standings points first." : "Teams are ranked by most wins first."} When teams are level, these rules are applied in the order below.
          The same order sets playoff seeds and decides who wins each division.
          {isCategoryLeague(league) && " This league decides each matchup by categories won, so ties are broken on categories won."}
        </p>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="rounded-lg border border-border bg-secondary/30 p-3 text-sm">
          <span className="text-muted-foreground mr-2">1st</span><span className="font-medium">{isCategoryLeague(league) ? "Most standings points" : "Most wins"}</span>
          <span className="text-xs text-muted-foreground ml-2">(always first)</span>
        </div>
        {order.map((id, i) => (
          <div key={id} className="flex items-center gap-3 rounded-lg border border-border p-3" data-testid={`tiebreaker-row-${id}`}>
            <span className="text-muted-foreground text-sm w-8">{i + 2}{["nd", "rd"][i] ?? "th"}</span>
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium">{labelOf(id).label}</p>
              <p className="text-xs text-muted-foreground">{labelOf(id).hint}</p>
            </div>
            <Button size="icon" variant="ghost" disabled={i === 0} aria-label={`Move ${labelOf(id).label} up`}
                    data-testid={`tiebreaker-up-${id}`} onClick={() => setOrder(move(order, i, -1))}><ArrowUp className="h-4 w-4" /></Button>
            <Button size="icon" variant="ghost" disabled={i === order.length - 1} aria-label={`Move ${labelOf(id).label} down`}
                    data-testid={`tiebreaker-down-${id}`} onClick={() => setOrder(move(order, i, 1))}><ArrowDown className="h-4 w-4" /></Button>
            <Switch checked aria-label={`Use ${labelOf(id).label}`} data-testid={`tiebreaker-toggle-${id}`}
                    onCheckedChange={() => setOrder(order.filter((x) => x !== id))} />
          </div>
        ))}
        {unused.map((o) => (
          <div key={o.id} className="flex items-center gap-3 rounded-lg border border-dashed border-border p-3 opacity-70" data-testid={`tiebreaker-row-${o.id}`}>
            <span className="w-8" />
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium">{o.label}</p>
              <p className="text-xs text-muted-foreground">{o.hint}</p>
            </div>
            <Switch checked={false} aria-label={`Use ${o.label}`} data-testid={`tiebreaker-toggle-${o.id}`}
                    onCheckedChange={() => setOrder([...order, o.id])} />
          </div>
        ))}
        {order.length === 0 && (
          <p className="text-xs text-amber-500" data-testid="tiebreakers-none-warning">
            With no tiebreakers on, teams level on wins are ordered arbitrarily (by team id).
          </p>
        )}
        <div className="flex gap-2 justify-end">
          <Button variant="outline" disabled={sameOrder(order, defaultsFor(league))} onClick={() => setOrder(defaultsFor(league))}
                  data-testid="tiebreakers-reset"><RotateCcw className="h-4 w-4 mr-2" />Reset to default</Button>
          <Button disabled={!changed || saving} onClick={() => setConfirming(true)} data-testid="tiebreakers-save">
            {saving ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Save className="h-4 w-4 mr-2" />}Save
          </Button>
        </div>
      </CardContent>
      <ConfirmLeagueChange open={confirming} title="Change the tiebreaker order?"
        detail="Teams that are level are separated by these rules, so the standings order can change."
        onCancel={() => setConfirming(false)} onConfirm={() => { setConfirming(false); save(); }} />
    </Card>
  );
}
