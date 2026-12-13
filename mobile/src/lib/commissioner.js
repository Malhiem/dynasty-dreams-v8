// Commissioner mode on mobile: who may use it, and the lineup / trade rules it applies to the team being viewed.
// The server is the authority (a commissioner acts on another team only through the audited routes); this shapes what to offer.

// Same rule as the server's is_league_manager: platform admin, commissioner, co-commissioner or league admin.
export function isLeagueManager(league, user) {
  if (!user) return false;
  if (user.is_admin || user.role === 'admin' || (user.roles || []).includes('admin')) return true;
  const id = user.id ?? user._id;
  if (id == null) return false;
  return [league?.commissioner_id, ...(league?.co_commissioners || []), ...(league?.admin_ids || [])]
    .some((c) => c != null && String(c) === String(id));
}

// ── Lineup moves ─────────────────────────────────────────────────────────────

const STARTING = new Set(['forward', 'defense', 'goalie']);
export const SECTION_LABELS = { forward: 'Starting lineup', defense: 'Starting lineup', goalie: 'Starting lineup', active: 'Roster', bench: 'Bench', ir: 'Injured reserve', 'ir-plus': 'IR+', taxi: 'Taxi squad', minors: 'Minors' };
export const sectionLabel = (section) => SECTION_LABELS[String(section || 'active').toLowerCase()] || 'Roster';

// The place a player counts as being in, so "move to" never offers the current one.
const group = (section) => (STARTING.has(section) ? 'starter' : section || 'active');

// Where a player can be moved. IR+, taxi and minors only exist when the league gives them room.
export function moveTargets(league, player) {
  const targets = [
    { key: 'starter', label: 'Starting lineup' },
    { key: 'bench', label: 'Bench' },
    { key: 'ir', label: 'Injured reserve', enabled: Number(league?.ir_slots) > 0 },
    { key: 'ir-plus', label: 'IR+', enabled: Number(league?.ir_plus_slots) > 0 },
    { key: 'taxi', label: 'Taxi squad', enabled: Number(league?.taxi_squad_size) > 0 },
    { key: 'minors', label: 'Minors', enabled: Number(league?.minors_spots) > 0 },
  ];
  const here = group(String(player?.roster_section || 'active').toLowerCase());
  return targets.filter((t) => t.enabled !== false && t.key !== here);
}

// The lineup section a target means for this player: starters sit in their position's section.
export function targetSection(targetKey, position) {
  if (targetKey !== 'starter') return targetKey;
  const pos = String(position || '').toUpperCase();
  if (pos === 'G') return 'goalie';
  if (pos === 'D' || pos === 'LHD' || pos === 'RHD') return 'defense';
  return 'forward';
}

// The full lineup to save: what the team already has, with this one player moved. (The lineup is saved whole.)
export function movedLineup(lineup, player, targetKey) {
  const section = targetSection(targetKey, player.position);
  return { ...(lineup || {}), [String(player.player_id)]: { section, slot: player.position || section.toUpperCase().slice(0, 3) } };
}

// ── Trades in review ─────────────────────────────────────────────────────────

// Open trades the team is in (as proposer, recipient or any party).
export function teamTrades(trades, teamId) {
  return (trades || []).filter((t) => t.proposer_team_id === teamId || t.target_team_id === teamId
    || (t.parties || []).some((p) => p.team_id === teamId));
}

// What a commissioner can do with a trade. The commissioner cannot accept for a team; only a trade in its review
// window can be cancelled, and one held at the veto threshold can be let through.
export function decisionsFor(trade) {
  if (trade.status !== 'pending') return [];
  return (trade.veto_review?.status === 'awaiting_commissioner') ? ['allow', 'cancel'] : ['cancel'];
}

export function tradeStatusLine(trade) {
  if (trade.status === 'pending') return trade.veto_review?.status === 'awaiting_commissioner' ? 'Held at the veto threshold' : 'In league review';
  return 'Waiting on the other team — no commissioner action';
}

export function tradeSummary(t) {
  const names = (list) => (list || []).slice(0, 2).map((a) => a.player_name).filter(Boolean).join(', ');
  const give = names(t.assets_offered);
  const get = names(t.assets_requested);
  return give || get ? `${give || '—'} for ${get || '—'}` : 'Picks / FAAB';
}

export const DECISION_TEXT = {
  cancel: { title: 'Cancel this trade?', body: 'It will be vetoed by the commissioner and shown that way in League History. This cannot be undone.', done: 'Trade cancelled', button: 'Cancel trade' },
  allow: { title: 'Let this trade through?', body: 'It reached the veto threshold. It will go on to process and the vote cannot hold it again.', done: 'Trade allowed to process', button: 'Let it through' },
};

// ── Server calls ─────────────────────────────────────────────────────────────

export async function saveMovedPlayer(api, teamId, player, targetKey) {
  const { data: current } = await api.get(`/teams/${teamId}/lineup`);
  const { data } = await api.post(`/teams/${teamId}/lineup`, { lineup: movedLineup(current?.lineup, player, targetKey) });
  return (data?.warnings || []).map((w) => w.message).filter(Boolean);
}

// On another team's behalf the server needs to be told it is a commissioner action; on your own team it is a normal drop/add.
export const dropPlayer = (api, teamId, playerId, isOwn) =>
  api.post(`/roster/${teamId}/drop`, { player_id: String(playerId), ...(isOwn ? {} : { as_commissioner: true }) });
export const addPlayer = (api, teamId, playerId, isOwn) =>
  api.post(`/roster/${teamId}/add`, { player_id: String(playerId), ...(isOwn ? {} : { as_commissioner: true }) });
