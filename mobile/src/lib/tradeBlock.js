// Trade block rules shared by the mobile Roster and Trade Block screens. Pure, so they can be tested.
// The server decides who may list what (your own team's players and picks only); this decides what to show.
import { formatMillions } from './cap';

const same = (a, b) => a != null && b != null && String(a) === String(b);

// The listing (if any) for one of a team's assets. kind is 'player' or 'pick'.
export function listingFor(items, teamId, kind, id) {
  const key = kind === 'pick' ? 'pick_id' : 'player_id';
  return (items || []).find((i) => i.item_type === kind && same(i.team_id, teamId) && same(i[key], id)) || null;
}

export const listedIds = (items, teamId, kind) => {
  const key = kind === 'pick' ? 'pick_id' : 'player_id';
  return new Set((items || []).filter((i) => i.item_type === kind && same(i.team_id, teamId) && i[key]).map((i) => String(i[key])));
};

// Body for POST /trade-block. Both the league and the team are sent; the server checks they are yours.
export const listingBody = (kind, id, { leagueId, teamId }) => ({
  item_type: kind, league_id: leagueId, team_id: teamId, looking_for: [],
  ...(kind === 'pick' ? { pick_id: String(id) } : { player_id: String(id) }),
});

// "2027 · Round 1", with the original team when the pick has been traded ("from Rival").
export function pickName(p) {
  const round = String(p.round ?? p.pick_round ?? '?').replace(/\D/g, '') || '?';
  const year = p.year ?? p.pick_year ?? '';
  return `${year} · Round ${round}${p.from ? ` · from ${p.from}` : ''}`.trim();
}

// A listed pick, as the trade block stores it (year and round, or a saved name).
export const listedPickName = (item) => (item.pick_year ? pickName(item) : (item.name || 'Draft pick'));

// The league's trade block grouped by team: your team first, then A–Z. Players by fantasy points, picks by year and round.
export function groupByTeam(items, myTeamId) {
  const teams = new Map();
  for (const i of items || []) {
    const key = i.team_id || `owner:${i.owner_id}`;
    if (!teams.has(key)) teams.set(key, { teamId: i.team_id || null, name: i.team_name || i.owner_name || 'Team', mine: same(i.team_id, myTeamId), players: [], picks: [] });
    teams.get(key)[i.item_type === 'pick' ? 'picks' : 'players'].push(i);
  }
  const roundOf = (i) => Number(String(i.pick_round ?? '').replace(/\D/g, '')) || 99;
  return [...teams.values()]
    .map((t) => ({
      ...t,
      players: t.players.sort((a, b) => (b.fantasy_points || 0) - (a.fantasy_points || 0)),
      picks: t.picks.sort((a, b) => (a.pick_year || 0) - (b.pick_year || 0) || roundOf(a) - roundOf(b)),
    }))
    .sort((a, b) => Number(b.mine) - Number(a.mine) || String(a.name).localeCompare(String(b.name)));
}

// One retained-salary line: "Name · 50% of $5.0M ($2.5M) · now with Rival · 2026".
export function retainedLine(e) {
  const parts = [e.player_name || 'Player'];
  if (e.pct != null) parts.push(`${Number(e.pct)}% kept`);
  parts.push(formatMillions(e.amount));
  if (e.traded_to_team_name) parts.push(`now with ${e.traded_to_team_name}`);
  if (e.season_year) parts.push(String(e.season_year));
  return parts.join(' · ');
}

// What the Retention tab says about a team. Teams that have not retained anything say so.
export function retentionHeadline(t) {
  if (!t.retained || t.retained.length === 0) return 'No salary retained';
  const slots = t.slots_total ? ` · slots ${t.slots_used}/${t.slots_total}` : '';
  return `${formatMillions(t.retained_total)} retained on ${t.retained.length} player${t.retained.length === 1 ? '' : 's'}${slots}`;
}
