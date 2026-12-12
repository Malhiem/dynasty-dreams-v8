import { useEffect, useState } from "react";
import api from "@/lib/api";

export interface CareerRow { season: string; team?: string | null; [stat: string]: string | number | null | undefined }
export interface PlayerProfile {
  age?: number | null;
  birth_date?: string | null;
  career?: { columns: string[]; rows: CareerRow[] };
}

const cache = new Map<string, Promise<PlayerProfile>>();

/** The player's profile (`GET /players/{id}`): age, date of birth and real NHL season totals. One request per player per page load. */
export function usePlayerProfile(playerId?: string | number | null, skip = false): { profile: PlayerProfile | null; loading: boolean } {
  const [profile, setProfile] = useState<PlayerProfile | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!playerId || skip) return;
    const id = String(playerId);
    if (!cache.has(id)) {
      cache.set(id, api.get(`/players/${id}`).then(({ data }) => data as PlayerProfile).catch((e) => { cache.delete(id); throw e; }));
    }
    let cancelled = false;
    setLoading(true);
    cache.get(id)!.then((p) => { if (!cancelled) setProfile(p); }).catch(() => { if (!cancelled) setProfile({}); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [playerId, skip]);
  return { profile, loading };
}
