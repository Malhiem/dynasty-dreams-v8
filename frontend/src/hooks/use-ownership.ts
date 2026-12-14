import { useEffect, useMemo, useState } from "react";
import api from "@/lib/api";
import { getOwnershipWindow, useOwnershipWindow } from "@/lib/ownership-window";
import type { OwnershipEntry, OwnershipMeta } from "@/lib/ownership-change";

/**
 * Ownership for a set of players: this league's % and the across-DynaStats % with its change over the window chosen
 * in the app preferences. Refetches when the players, league or window change (or `refreshKey` is bumped).
 */
export function useOwnership(playerIds: Array<string | number | null | undefined>, leagueId?: string, refreshKey?: unknown) {
  const [window] = useOwnershipWindow();
  const ids = useMemo(() => Array.from(new Set(playerIds.filter((p) => p != null && p !== "").map(String))).sort(), [playerIds]);
  const key = ids.join(",");
  const [state, setState] = useState<{ map: Record<string, OwnershipEntry>; meta: OwnershipMeta }>({ map: {}, meta: {} });

  useEffect(() => {
    if (!key) { setState({ map: {}, meta: {} }); return; }
    let cancelled = false;
    api.post("/players/ownership-bulk", { player_ids: key.split(","), league_id: leagueId, window })
      .then(({ data }) => {
        if (cancelled) return;
        const meta = data?.change || {};
        // Each entry carries the window's details, so a cell only needs its own entry to explain a "—".
        const map = Object.fromEntries(Object.entries<OwnershipEntry>(data?.ownership || {}).map(([id, e]) => [id, { ...e, change_meta: meta }]));
        setState({ map, meta });
      })
      .catch(() => { if (!cancelled) setState({ map: {}, meta: {} }); });
    return () => { cancelled = true; };
  }, [key, leagueId, window, refreshKey]);

  return { ownership: state.map, meta: state.meta, window };
}

/** One player's ownership entry for a toast card, for the window chosen in the preferences. Undefined if it cannot be had. */
export async function fetchOwnershipEntry(playerId: string | number, leagueId?: string): Promise<OwnershipEntry | undefined> {
  const id = String(playerId);
  try {
    const { data } = await api.post("/players/ownership-bulk", { player_ids: [id], league_id: leagueId, window: getOwnershipWindow() });
    return data?.ownership?.[id] ? { ...data.ownership[id], change_meta: data?.change || {} } : undefined;
  } catch {
    return undefined;
  }
}
