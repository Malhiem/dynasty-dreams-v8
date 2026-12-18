import { useEffect, useState } from "react";
import api from "@/lib/api";

interface Stage { wins: number; losses: number; ties: number; points_for: number; points_against: number }
interface Row { team_id: string; team_name: string; seed: number | null; playoff: Stage; consolation: Stage }

const played = (s: Stage) => s.wins + s.losses + s.ties > 0;
export const stageRecord = (s: Stage) => `${s.wins}-${s.losses}${s.ties ? `-${s.ties}` : ""}`;

/** Playoff results, kept apart from the regular-season standings (which stop moving once the playoffs start). */
export default function PlayoffStandings({ leagueId, refreshKey }: { leagueId: string; refreshKey?: unknown }) {
  const [rows, setRows] = useState<Row[]>([]);
  const [categoryLeague, setCategoryLeague] = useState(false);
  useEffect(() => {
    let cancelled = false;
    api.get(`/leagues/${leagueId}/playoff-standings`)
      .then(({ data }) => { if (!cancelled) { setRows(data.standings || []); setCategoryLeague(!!data.category_league); } })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [leagueId, refreshKey]);

  if (!rows.some((r) => played(r.playoff) || played(r.consolation))) return null;
  const showConsolation = rows.some((r) => played(r.consolation));
  return (
    <div className="stat-card p-0 overflow-hidden" data-testid="playoff-standings">
      <div className="px-4 py-3 border-b border-border">
        <h3 className="text-sm font-bold text-foreground">Playoff standings</h3>
        <p className="text-xs text-muted-foreground">Playoff results only. They do not change the regular-season standings.</p>
      </div>
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-border bg-secondary/30 text-xs font-medium text-muted-foreground">
            <th className="w-12 py-2 text-center">Seed</th>
            <th className="py-2 text-left pl-2">Team</th>
            <th className="w-20 py-2 text-center">W-L-T</th>
            {!categoryLeague && <th className="w-16 py-2 text-right">PF</th>}
            {!categoryLeague && <th className="w-16 py-2 text-right">PA</th>}
            {showConsolation && <th className="w-28 py-2 text-center pr-2">Consolation</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.team_id} className="border-b border-border/50 last:border-0" data-testid={`playoff-standings-row-${r.team_id}`}>
              <td className="py-2 text-center text-muted-foreground">{r.seed ?? "-"}</td>
              <td className="py-2 pl-2 font-medium">{r.team_name}</td>
              <td className="py-2 text-center font-medium">{stageRecord(r.playoff)}</td>
              {!categoryLeague && <td className="py-2 text-right">{r.playoff.points_for}</td>}
              {!categoryLeague && <td className="py-2 text-right text-muted-foreground">{r.playoff.points_against}</td>}
              {showConsolation && <td className="py-2 text-center pr-2 text-muted-foreground">{played(r.consolation) ? stageRecord(r.consolation) : "-"}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
