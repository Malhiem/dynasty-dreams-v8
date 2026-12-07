// @ts-nocheck
/**
 * Admin: a league's settings changes from the last 30 days, with a one-click restore.
 *
 * Endpoints used:
 *   GET  /api/admin/leagues/search?q=
 *   GET  /api/admin/leagues/{id}/settings-history
 *   POST /api/admin/leagues/{id}/settings-history/{entry}/restore
 */
import { useCallback, useState } from "react";
import { toast } from "sonner";
import { History, RotateCcw, Search } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import api from "@/lib/api";
import { showValue } from "./settingsHistory";


export default function LeagueSettingsHistoryPanel() {
  const [query, setQuery] = useState("");
  const [leagues, setLeagues] = useState([]);
  const [league, setLeague] = useState(null);
  const [changes, setChanges] = useState([]);
  const [confirm, setConfirm] = useState(null);   // { entry, through }
  const [busy, setBusy] = useState(false);

  const search = async () => {
    try { setLeagues((await api.get("/admin/leagues/search", { params: { q: query } })).data.leagues || []); }
    catch { toast.error("League search failed"); }
  };
  const load = useCallback(async (lg) => {
    setLeague(lg);
    try { setChanges((await api.get(`/admin/leagues/${lg.id}/settings-history`)).data.changes || []); }
    catch { toast.error("Could not load the settings history"); }
  }, []);

  const restore = async () => {
    setBusy(true);
    try {
      const { data } = await api.post(`/admin/leagues/${league.id}/settings-history/${confirm.entry.id}/restore`, null, { params: { through: confirm.through } });
      toast.success(`Restored ${data.restored.join(", ")}${data.versions > 1 ? ` across ${data.versions} changes` : ""}` + (data.skipped.length ? `; left ${data.skipped.map((s) => s.field).join(", ")} (changed again since)` : ""));
      setConfirm(null);
      await load(league);
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Restore failed");
    } finally { setBusy(false); }
  };

  return (
    <Card data-testid="settings-history-panel">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base"><History className="h-4 w-4" /> League settings history</CardTitle>
        <p className="text-sm text-muted-foreground">Changes made to a league's settings in the last 30 days. Restore puts a change's previous values back.</p>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex gap-2">
          <Input placeholder="League name or id" value={query} onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => e.key === "Enter" && search()} data-testid="settings-history-search" />
          <Button variant="outline" onClick={search}><Search className="h-4 w-4" /></Button>
        </div>
        {leagues.length > 0 && !league && (
          <ul className="space-y-1">
            {leagues.map((lg) => (
              <li key={lg.id}><button className="text-sm underline" onClick={() => load(lg)} data-testid={`settings-history-league-${lg.id}`}>{lg.name} <span className="text-muted-foreground">· {lg.season}</span></button></li>
            ))}
          </ul>
        )}
        {league && (
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <div className="font-medium">{league.name}</div>
              <Button variant="ghost" size="sm" onClick={() => { setLeague(null); setChanges([]); }}>Change league</Button>
            </div>
            {changes.length === 0 && <p className="text-sm text-muted-foreground">No settings changes in the last 30 days.</p>}
            {changes.map((c, idx) => (
              <div key={c.id} className="rounded-lg border border-border p-3 space-y-1" data-testid={`settings-history-entry-${c.id}`}>
                <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <span>{new Date(c.changed_at).toLocaleString()} · {c.changed_by_name} ({c.role}){c.restores ? " · a restore" : ""}</span>
                  {c.restored_at ? <span>Restored by {c.restored_by_name}</span> : (
                    <Button size="sm" variant="outline" onClick={() => setConfirm({ entry: c, through: false })} data-testid={`settings-history-restore-${c.id}`}><RotateCcw className="h-3.5 w-3.5 mr-1" />Restore</Button>
                  )}
                  {idx > 0 && (
                    <Button size="sm" variant="outline" onClick={() => setConfirm({ entry: c, through: true })} data-testid={`settings-history-restore-through-${c.id}`}>Back to before this</Button>
                  )}
                </div>
                {Object.entries(c.changes).map(([field, v]) => (
                  <div key={field} className="text-sm"><span className="font-mono">{field}</span>: <span className="text-muted-foreground">{showValue(v.from)}</span> → {showValue(v.to)}</div>
                ))}
              </div>
            ))}
          </div>
        )}
      </CardContent>
      <Dialog open={!!confirm} onOpenChange={(o) => !o && setConfirm(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{confirm?.through ? "Go back to before this change?" : "Restore these settings?"}</DialogTitle>
            <DialogDescription>
              {confirm?.through
                ? `${league?.name} goes back to how it was before this change, undoing this change and every later one (including format changes), newest first.`
                : `${league?.name} goes back to the previous values below.`} A setting that cannot be put back in step is left as it is. The restore is recorded and can be undone.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1 text-sm">
            {confirm && Object.entries(confirm.entry.changes).map(([f, v]) => <div key={f}><span className="font-mono">{f}</span> → {showValue(v.from)}</div>)}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(null)}>Cancel</Button>
            <Button onClick={restore} disabled={busy} data-testid="settings-history-confirm">Restore</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
