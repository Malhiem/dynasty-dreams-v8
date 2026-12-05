import { useEffect, useState } from "react";
import { Award, Loader2, Save } from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import { useActiveLeague } from "@/hooks/use-active-league";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { togglesToSave, trophiesFor, trophyOn } from "./trophies";
import { scoringFamily } from "./scoringFamily";

/** Which trophies the league gives out. Off trophies are hidden in the Trophy Room and League History. */
export default function TrophyTogglesCard() {
  const { league, reloadMyLeagues } = useActiveLeague();
  const [off, setOff] = useState<Record<string, boolean>>({});
  const [saving, setSaving] = useState(false);
  useEffect(() => setOff(togglesToSave(league?.trophies_enabled || {})), [league?.id, league?.trophies_enabled]);

  const on = (id: string) => trophyOn(off, id);
  const changed = JSON.stringify(Object.keys(off).sort()) !== JSON.stringify(Object.keys(togglesToSave(league?.trophies_enabled || {})).sort());
  const flip = (id: string, value: boolean) => setOff((prev) => {
    const next = { ...prev };
    if (value) delete next[id]; else next[id] = false;
    return next;
  });

  const save = async () => {
    setSaving(true);
    try {
      await api.put(`/leagues/${league.id}`, { trophies_enabled: togglesToSave(off) });
      toast.success("Trophies saved");
      reloadMyLeagues?.();
    } catch (e: any) {
      toast.error(e?.response?.data?.detail?.[0]?.msg || e?.response?.data?.detail || "Could not save the trophies");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card className="bg-card border-border" data-testid="trophy-toggles-card">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg"><Award className="h-5 w-5 text-primary" />Trophies</CardTitle>
        <p className="text-sm text-muted-foreground">
          Choose which trophies your league gives out. A trophy that is switched off is hidden in the Trophy Room and League History;
          nothing is deleted, so it returns when switched back on. Team awards that conditional trades depend on are not affected.
        </p>
      </CardHeader>
      <CardContent className="space-y-2">
        {trophiesFor(scoringFamily(league)).map((t) => (
          <div key={t.id} className="flex items-center gap-3 rounded-lg border border-border p-3" data-testid={`trophy-row-${t.id}`}>
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium">{t.label}</p>
              <p className="text-xs text-muted-foreground">{t.hint}</p>
            </div>
            <Switch checked={on(t.id)} aria-label={`Give out ${t.label}`} data-testid={`trophy-toggle-${t.id}`} onCheckedChange={(v) => flip(t.id, v)} />
          </div>
        ))}
        <div className="flex justify-end pt-1">
          <Button disabled={!changed || saving} onClick={save} data-testid="trophies-save">
            {saving ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Save className="h-4 w-4 mr-2" />}Save
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
