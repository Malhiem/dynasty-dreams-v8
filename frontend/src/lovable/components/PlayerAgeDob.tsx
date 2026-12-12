import { useEffect, useState } from "react";
import api from "@/lib/api";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function formatDob(iso?: string | null): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
  return m ? `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}, ${m[1]}` : null;
}

/**
 * "Age 24 · Born Mar 1, 2002" for a player card. Uses the age / birth date the caller already has and, when the
 * birth date is missing, loads the player's profile once to get it. Shows "—" for anything not on record.
 */
export function PlayerAgeDob({ playerId, age, birthDate }: { playerId?: string | number; age?: number | null; birthDate?: string | null }) {
  const [loaded, setLoaded] = useState<{ age?: number | null; birth_date?: string | null } | null>(null);
  useEffect(() => {
    if (birthDate || !playerId) return;
    let cancelled = false;
    api.get(`/players/${playerId}`)
      .then(({ data }) => { if (!cancelled) setLoaded({ age: data?.age, birth_date: data?.birth_date }); })
      .catch(() => { if (!cancelled) setLoaded({}); });
    return () => { cancelled = true; };
  }, [playerId, birthDate]);
  const dob = formatDob(birthDate || loaded?.birth_date);
  const years = loaded?.age ?? age;
  return (
    <span className="text-sm text-muted-foreground" data-testid="player-age-dob">
      • Age {years ?? "—"} · Born {dob ?? "—"}
    </span>
  );
}
