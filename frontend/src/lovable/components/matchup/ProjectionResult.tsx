import { Minus, TrendingDown, TrendingUp } from "lucide-react";
import { RESULT_LABEL, RESULT_TONE, projectionNote, rateBasisText, signed, type PlayerProjection, type TeamProjection } from "./weekProjection";

const ICON = { exceeded: TrendingUp, met: Minus, below: TrendingDown };

/** Under a player's score: difference from projection (coloured), then the projection and why games differ. */
export function PlayerProjectionLine({ proj }: { proj: PlayerProjection }) {
  const Icon = ICON[proj.result];
  const note = projectionNote(proj);
  const basis = rateBasisText(proj);
  return (
    <div className="flex flex-col items-end" data-testid={`projection-player-${proj.player_id}`} data-result={proj.result}
         title={basis ? `${RESULT_LABEL[proj.result]}. ${basis}.` : undefined}>
      <p className={`text-xs font-medium tabular-nums flex items-center gap-1 ${RESULT_TONE[proj.result]}`} title={RESULT_LABEL[proj.result]}>
        <Icon className="h-3 w-3" aria-hidden />
        {signed(proj.difference)}
      </p>
      <p className="text-[11px] text-muted-foreground tabular-nums">Proj {proj.projected.toFixed(1)}</p>
      {note && <p className="text-[10px] text-muted-foreground text-right leading-tight">{note}</p>}
    </div>
  );
}

/** Under a team's score on the scoreboard. */
export function TeamProjectionLine({ proj }: { proj: TeamProjection }) {
  const Icon = ICON[proj.result];
  return (
    <div className="mt-1" data-testid="projection-team" data-result={proj.result}>
      <p className={`text-xs font-medium flex items-center justify-center gap-1 ${RESULT_TONE[proj.result]}`}>
        <Icon className="h-3 w-3" aria-hidden />
        {RESULT_LABEL[proj.result].replace(" projection", "")}
      </p>
      <p className="text-[11px] text-muted-foreground tabular-nums">Proj {proj.projected.toFixed(1)} ({signed(proj.actual - proj.projected)})</p>
    </div>
  );
}
