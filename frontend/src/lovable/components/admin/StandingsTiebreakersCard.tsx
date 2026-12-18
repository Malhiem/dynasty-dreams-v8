import { useEffect, useState } from "react";
import { ArrowDown, ArrowUp, Loader2, RotateCcw, Save, Scale } from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import { useActiveLeague } from "@/hooks/use-active-league";
import { Button } from "@/components/ui/button";
import ConfirmLeagueChange from "./ConfirmLeagueChange";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { activeTiebreakers, DEFAULT_PLAYOFF_TIEBREAKERS, defaultsFor, isCategoryLeague, move, optionsFor, playoffOptionsFor, sameOrder } from "./tiebreakers";

/** League Administration: the order that breaks ties between teams level on wins (`playoff`: a tied playoff matchup). */
export default function StandingsTiebreakersCard({ playoff = false }: { playoff?: boolean }) {
  const { league, reloadMyLeagues } = useActiveLeague();
  const field = playoff ? "playoff_tiebreakers" : "standings_tiebreakers";
  const tid = (id: string) => (playoff ? `playoff-${id}` : id);
  const options = playoff ? playoffOptionsFor(league) : optionsFor(league);
  const defaults = () => (playoff ? [...DEFAULT_PLAYOFF_TIEBREAKERS] : defaultsFor(league));
  const labelOf = (id: string) => options.find((o) => o.id === id)!;
  const saved = activeTiebreakers(league?.[field], league, playoff);
  const [chosen, setOrder] = useState<string[]>(saved);
  // The league can load, or change format, after this mounts: never show a rule its format does not have.
  const order = chosen.filter((id) => options.some((o) => o.id === id));
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  useEffect(() => setOrder(activeTiebreakers(league?.[field], league, playoff)), [league?.id, league?.[field], league?.scoring_format]);

  const unused = options.filter((o) => !order.includes(o.id));
  const changed = !sameOrder(order, saved);

  const save = async () => {
    setSaving(true);
    try {
      await api.put(`/leagues/${league.id}`, { [field]: order });
      toast.success(playoff ? "Playoff tiebreaker order saved" : "Tiebreaker order saved");
      reloadMyLeagues?.();
    } catch (e: any) {
      toast.error(e?.response?.data?.detail?.[0]?.msg || e?.response?.data?.detail || "Could not save the tiebreaker order");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card className="bg-card border-border" data-testid={tid("standings-tiebreakers-card")}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg"><Scale className="h-5 w-5 text-accent" />{playoff ? "Playoff tiebreakers" : "Standings tiebreakers"}</CardTitle>
        {playoff ? (
          <p className="text-sm text-muted-foreground">
            When a playoff matchup ends level, these rules are applied in the order below and the first one that separates the two teams
            decides who advances. They are judged on regular-season results. If none separates them, the commissioner marks the winner.
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">
            {isCategoryLeague(league) ? "Teams are ranked by standings points first." : "Teams are ranked by most wins first."} When teams are level, these rules are applied in the order below.
            The same order sets playoff seeds and decides who wins each division.
            {isCategoryLeague(league) && " This league decides each matchup by categories won, so ties are broken on categories won."}
          </p>
        )}
      </CardHeader>
      <CardContent className="space-y-3">
        {!playoff && <div className="rounded-lg border border-border bg-secondary/30 p-3 text-sm">
          <span className="text-muted-foreground mr-2">1st</span><span className="font-medium">{isCategoryLeague(league) ? "Most standings points" : "Most wins"}</span>
          <span className="text-xs text-muted-foreground ml-2">(always first)</span>
        </div>}
        {order.map((id, i) => (
          <div key={id} className="flex items-center gap-3 rounded-lg border border-border p-3" data-testid={tid(`tiebreaker-row-${id}`)}>
            <span className="text-muted-foreground text-sm w-8">{i + (playoff ? 1 : 2)}{(playoff ? ["st", "nd", "rd"] : ["nd", "rd"])[i] ?? "th"}</span>
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium">{labelOf(id).label}</p>
              <p className="text-xs text-muted-foreground">{labelOf(id).hint}</p>
            </div>
            <Button size="icon" variant="ghost" disabled={i === 0} aria-label={`Move ${labelOf(id).label} up`}
                    data-testid={tid(`tiebreaker-up-${id}`)} onClick={() => setOrder(move(order, i, -1))}><ArrowUp className="h-4 w-4" /></Button>
            <Button size="icon" variant="ghost" disabled={i === order.length - 1} aria-label={`Move ${labelOf(id).label} down`}
                    data-testid={tid(`tiebreaker-down-${id}`)} onClick={() => setOrder(move(order, i, 1))}><ArrowDown className="h-4 w-4" /></Button>
            <Switch checked aria-label={`Use ${labelOf(id).label}`} data-testid={tid(`tiebreaker-toggle-${id}`)}
                    onCheckedChange={() => setOrder(order.filter((x) => x !== id))} />
          </div>
        ))}
        {unused.map((o) => (
          <div key={o.id} className="flex items-center gap-3 rounded-lg border border-dashed border-border p-3 opacity-70" data-testid={tid(`tiebreaker-row-${o.id}`)}>
            <span className="w-8" />
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium">{o.label}</p>
              <p className="text-xs text-muted-foreground">{o.hint}</p>
            </div>
            <Switch checked={false} aria-label={`Use ${o.label}`} data-testid={tid(`tiebreaker-toggle-${o.id}`)}
                    onCheckedChange={() => setOrder([...order, o.id])} />
          </div>
        ))}
        {order.length === 0 && (
          <p className="text-xs text-amber-500" data-testid={tid("tiebreakers-none-warning")}>
            {playoff ? "With no tiebreakers on, a tied playoff matchup waits for the commissioner to mark the winner." : "With no tiebreakers on, teams level on wins are ordered arbitrarily (by team id)."}
          </p>
        )}
        <div className="flex gap-2 justify-end">
          <Button variant="outline" disabled={sameOrder(order, defaults())} onClick={() => setOrder(defaults())}
                  data-testid={tid("tiebreakers-reset")}><RotateCcw className="h-4 w-4 mr-2" />Reset to default</Button>
          <Button disabled={!changed || saving} onClick={() => setConfirming(true)} data-testid={tid("tiebreakers-save")}>
            {saving ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Save className="h-4 w-4 mr-2" />}Save
          </Button>
        </div>
      </CardContent>
      <ConfirmLeagueChange open={confirming} title={playoff ? "Change the playoff tiebreakers?" : "Change the tiebreaker order?"}
        detail={playoff ? "Tied playoff matchups are settled by these rules." : "Teams that are level are separated by these rules, so the standings order can change."}
        onCancel={() => setConfirming(false)} onConfirm={() => { setConfirming(false); save(); }} />
    </Card>
  );
}
