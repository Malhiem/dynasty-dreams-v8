import { useEffect, useRef } from "react";
import { toast } from "sonner";

export const TRADE_BLOCK_TOAST_ID = "trade-block-batch";

/**
 * The queue behind the trade-block bullhorns: players waiting to be listed together, and their ownership figures.
 *
 * The queue belongs to one team in one league. It is emptied, and its toast dismissed, when either changes, so players
 * queued for one team cannot be submitted for another.
 */
export function useTradeBlockBatch(leagueId: string | undefined, teamId: string | null | undefined) {
  const batchRef = useRef<Map<string, any>>(new Map());
  const ownershipRef = useRef<Record<string, any>>({});
  useEffect(() => {
    batchRef.current.clear();
    ownershipRef.current = {};
    toast.dismiss(TRADE_BLOCK_TOAST_ID);
  }, [leagueId, teamId]);
  return { batchRef, ownershipRef, toastId: TRADE_BLOCK_TOAST_ID };
}
