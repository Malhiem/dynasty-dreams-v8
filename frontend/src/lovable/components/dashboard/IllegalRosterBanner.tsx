import { useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import api from "@/lib/api";

interface Reason { code: string; label: string; detail: string; player_id?: string }

/**
 * Banner shown above the roster whenever the team is illegal under the league's rules, listing every reason. This
 * includes a minors player who has aged out or played past the league's limits and so lost prospect status.
 * Renders nothing for a compliant roster.
 */
export function IllegalRosterBanner({ teamId }: { teamId: string }) {
  const [reasons, setReasons] = useState<Reason[]>([]);
  useEffect(() => {
    let cancelled = false;
    api.get(`/teams/${teamId}/compliance`)
      .then(({ data }) => { if (!cancelled) setReasons(data?.compliant ? [] : data?.reasons || []); })
      .catch(() => { if (!cancelled) setReasons([]); });
    return () => { cancelled = true; };
  }, [teamId]);
  if (reasons.length === 0) return null;
  return (
    <div className="rounded-md border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-300" role="alert" data-testid="illegal-roster-banner">
      <div className="flex items-center gap-2 font-semibold"><AlertTriangle className="h-4 w-4" /> This roster is illegal</div>
      <ul className="mt-1 list-disc pl-6 space-y-0.5">
        {reasons.map((r, i) => <li key={`${r.code}-${r.player_id ?? i}`} data-testid={`illegal-banner-reason-${r.code}`}>{r.label}: {r.detail}</li>)}
      </ul>
    </div>
  );
}
