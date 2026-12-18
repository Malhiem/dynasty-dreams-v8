// @ts-nocheck
import { useState } from "react";
import { ShieldAlert, RefreshCw, ChevronDown, ChevronUp, Gavel } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/contexts/AuthContext";
import ScoreAdjustmentDialog from "./ScoreAdjustmentDialog";
import { describeEntry, categoryLabel } from "./scoreAdjustmentText";

/**
 * Transparency strip for a closed matchup. Everyone in the league sees when a
 * result was changed after the week closed: by the NHL correcting a stat, or by
 * the commissioner (with every adjustment and its reason). The commissioner also
 * gets the "Adjust score" button here.
 */
export default function ScoreAdjustmentNotice({ matchup, league, teams = [], onChanged }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [dialog, setDialog] = useState(false);
  if (!matchup) return null;
  const info = matchup.intervention;
  const isCommissioner = !!user && league?.commissioner_id === user.id;
  const canAdjust = isCommissioner && matchup.status === "completed";
  if (!info && !canAdjust) return null;

  const nameOf = (id) => teams.find((t) => t.id === id)?.name || "Team";
  const homeName = nameOf(matchup.home_team_id);
  const awayName = nameOf(matchup.away_team_id);
  const byCommissioner = !!info && (info.adjusted || info.history?.length > 0);
  const Icon = byCommissioner ? ShieldAlert : RefreshCw;
  const tone = byCommissioner
    ? "border-amber-400/40 bg-amber-500/10 text-amber-200"
    : "border-sky-400/30 bg-sky-500/10 text-sky-200";
  const final = `${homeName} ${Number(matchup.home_score ?? 0).toFixed(1)} – ${Number(matchup.away_score ?? 0).toFixed(1)} ${awayName}`;
  const headline = byCommissioner
    ? "Score changed by the commissioner after the week closed"
    : "Re-scored after an NHL stat correction";

  return (
    <div className="space-y-2" data-testid="score-adjustment-notice">
      {info && (
        <div className={`rounded-md border px-3 py-2 text-xs ${tone}`}>
          <button type="button" className="flex w-full items-center gap-2 text-left font-medium"
            onClick={() => setOpen((v) => !v)} aria-expanded={open} data-testid="score-adjustment-toggle">
            <Icon className="h-3.5 w-3.5 shrink-0" />
            <span className="flex-1">{headline}</span>
            {open ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </button>
          {open && (
            <div className="mt-2 space-y-2 text-[11px] leading-relaxed text-foreground/80" data-testid="score-adjustment-details">
              <p data-testid="score-adjustment-final"><b>Official result:</b> {final}</p>
              {info.rescored && (
                <p>Scores were recalculated {info.rescore_count > 1 ? `${info.rescore_count} times` : "once"} from the latest official stats
                  {info.rescored_at ? ` (last ${new Date(info.rescored_at).toLocaleString()})` : ""}.</p>
              )}
              {(info.adjusted_categories?.length > 0 || info.overridden_categories?.length > 0) && (
                <p>
                  {info.adjusted_categories?.length > 0 && <>Stats adjusted in: <b>{info.adjusted_categories.map(categoryLabel).join(", ")}</b>. </>}
                  {info.overridden_categories?.length > 0 && <>Category awarded by the commissioner: <b>{info.overridden_categories.map(categoryLabel).join(", ")}</b> (the stats shown are the real ones).</>}
                </p>
              )}
              {(info.history || []).map((e, i) => (
                <div key={i} className="rounded border border-border/40 bg-background/40 px-2 py-1.5" data-testid="score-adjustment-entry">
                  <div className="font-semibold">{e.reason}</div>
                  <div>{describeEntry(e, homeName, awayName).join(" · ")}</div>
                  <div className="text-muted-foreground">{e.by}{e.at ? ` · ${new Date(e.at).toLocaleString()}` : ""}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      {canAdjust && (
        <Button size="sm" variant="outline" className="h-7 gap-1.5 text-xs" onClick={() => setDialog(true)} data-testid="adjust-score-open">
          <Gavel className="h-3.5 w-3.5" /> Adjust score
        </Button>
      )}
      {canAdjust && (
        <ScoreAdjustmentDialog open={dialog} onOpenChange={setDialog} matchup={matchup} league={league}
          homeName={homeName} awayName={awayName} onChanged={onChanged} />
      )}
    </div>
  );
}
