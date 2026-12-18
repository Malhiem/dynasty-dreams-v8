import { ArrowDown, ArrowUp, Minus } from "lucide-react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { useOwnershipWindow, windowShort } from "@/lib/ownership-window";
import { describeChange, directionOf, formatChange, type OwnershipEntry, type OwnershipMeta } from "@/lib/ownership-change";

const TONE = { up: "text-emerald-400", down: "text-rose-400", flat: "text-muted-foreground", none: "text-muted-foreground" };

/** The change in across-DynaStats ownership over the chosen window, in percentage points ("—" when there is no history yet). */
export function OwnershipChange({ ownership, meta, playerId, showWindow = false }: {
  ownership?: OwnershipEntry; meta?: OwnershipMeta; playerId?: string | number; showWindow?: boolean;
}) {
  const [window] = useOwnershipWindow();
  const change = ownership?.global_change;
  const dir = directionOf(change);
  const Icon = dir === "up" ? ArrowUp : dir === "down" ? ArrowDown : Minus;
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span className={`inline-flex items-center gap-0.5 text-[11px] font-semibold cursor-help ${TONE[dir]}`}
            data-testid={`ownership-change-${playerId ?? "x"}`} data-direction={dir} data-window={window}>
            {dir !== "none" && <Icon className="h-3 w-3" aria-hidden />}
            {change == null ? "—" : formatChange(change)}
            {showWindow && <span className="font-normal text-muted-foreground ml-0.5">{windowShort(window)}</span>}
          </span>
        </TooltipTrigger>
        <TooltipContent side="top" className="text-[11px] max-w-[240px]">{describeChange(ownership, meta ?? ownership?.change_meta, window)}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

/** "League 12.5% · DS 0.3% ▲ +0.1": where a player is owned, with the change. Either figure is skipped when unknown. */
export function OwnershipLine({ ownership, meta, playerId }: { ownership?: OwnershipEntry; meta?: OwnershipMeta; playerId?: string | number }) {
  if (!ownership) return null;
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground flex-wrap" data-testid={`ownership-line-${playerId ?? "x"}`}>
      {ownership.league_pct != null && <span><span className="text-cyan-300 font-semibold">{ownership.league_pct}%</span> league</span>}
      {ownership.global_pct != null && <span><span className="text-foreground font-semibold">{ownership.global_pct}%</span> DS</span>}
      <OwnershipChange ownership={ownership} meta={meta} playerId={playerId} />
    </span>
  );
}
