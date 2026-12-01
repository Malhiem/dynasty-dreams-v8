// Trade maker logic shared by the mobile Trade Maker screen. Payloads match
// what the web trade maker sends (TradeProposalModal / TradeBuilderContext).

// Normalise roster and pick rows from the API into {id, name, position, team}
// and {id, year, round, from}. Same fallbacks the web modal uses.
export function playerRows(players) {
  return (players || [])
    .map((p) => ({
      id: String(p.player_id || p._id || p.id || ''),
      name: p.name,
      position: p.position || '—',
      team: p.team || p.nhl_team || '',
    }))
    .filter((p) => p.id);
}

export function pickRows(data) {
  const raw = Array.isArray(data) ? data : (data?.picks || data?.items || []);
  return raw
    .map((p) => ({
      id: String(p._id || p.pick_id || p.id || ''),
      year: p.year || p.pick_year,
      round: p.round || p.pick_round,
      from: p.original_team_name || p.from_team_name || null,
    }))
    .filter((p) => p.id);
}

export const pickLabel = (p) => `${p.year || ''} round ${p.round || '?'} pick${p.from ? ` (${p.from})` : ''}`.trim();

export function toggleId(list, id) {
  return list.includes(id) ? list.filter((x) => x !== id) : [...list, id];
}

// A new proposal or a counter: the other team's players, and my players and picks.
export function proposalAssets({ theirPlayerIds = [], myPlayerIds = [], myPickIds = [] }) {
  return {
    assets_requested: theirPlayerIds.map((id) => ({ asset_type: 'player', player_id: id })),
    assets_offered: [
      ...myPlayerIds.map((id) => ({ asset_type: 'player', player_id: id })),
      ...myPickIds.map((id) => ({ asset_type: 'pick', pick_id: id })),
    ],
  };
}

export function buildProposal({ leagueId, targetTeamId, message, responseDeadline, ...sel }) {
  return {
    league_id: leagueId,
    target_team_id: targetTeamId,
    ...proposalAssets(sel),
    message: (message || '').trim() || undefined,
    response_deadline: responseDeadline || 'indefinite',
  };
}

export function buildCounter({ message, responseDeadline, ...sel }) {
  return {
    action: 'counter',
    ...proposalAssets(sel),
    message: (message || '').trim() || undefined,
    response_deadline: responseDeadline || 'indefinite',
  };
}

// Wire shape of one in-draft pick-trade asset.
const wire = (a) => (a.kind === 'pick'
  ? { type: 'pick', pick_id: a.id, year: Number(a.year) || undefined, round: a.round ? Number(a.round) : undefined }
  : { type: 'player', player_id: a.id, player_name: a.name, position: a.position });

// Editing a pick trade: `selected` is [{kind, id, ownerTeamId, ...}] across both
// teams; each side of the trade is whatever its team owns.
export function buildPickTradeEdit({ selected, proposerTeamId, receiverTeamId, responseDeadline }) {
  return {
    proposer_assets: selected.filter((a) => a.ownerTeamId === proposerTeamId).map(wire),
    receiver_assets: selected.filter((a) => a.ownerTeamId === receiverTeamId).map(wire),
    response_deadline: responseDeadline || 'indefinite',
  };
}

// Rebuild the selection from a trade's wire assets so Edit opens prefilled.
export function selectionFromWire(assets, ownerTeamId) {
  return (assets || []).map((a) => (a.type === 'pick'
    ? { kind: 'pick', id: String(a.pick_id || `${a.year}-${a.round}-${ownerTeamId}`), year: a.year, round: a.round, ownerTeamId }
    : { kind: 'player', id: String(a.player_id), name: a.player_name, position: a.position, ownerTeamId }));
}

export const canSend = ({ offered = 0, requested = 0 }) => offered + requested > 0;
