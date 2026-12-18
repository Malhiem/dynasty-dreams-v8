import { useActiveLeague } from "@/hooks/use-active-league";
import { useOwnership } from "@/hooks/use-ownership";
import { OwnershipLine } from "@/components/player/OwnershipChange";

/** One player's ownership (league %, across-DynaStats % and its change) for a card. Uses the active league unless given one. */
export function PlayerCardOwnership({ playerId, leagueId }: { playerId?: string | number; leagueId?: string }) {
  const { league } = useActiveLeague();
  const { ownership } = useOwnership([playerId], leagueId ?? league?.id);
  const entry = playerId != null ? ownership[String(playerId)] : undefined;
  return entry ? <div className="mt-1" data-testid="player-card-ownership"><OwnershipLine ownership={entry} playerId={playerId} /></div> : null;
}
