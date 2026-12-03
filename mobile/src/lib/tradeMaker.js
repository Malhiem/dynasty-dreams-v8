// Trade builder logic for the mobile Trade Maker. It follows the web builder
// (frontend/src/lovable/state/TradeBuilderContext.jsx and PickUpgradeEditor.tsx):
// every asset has an owner team and a receiving team; one other team is a normal
// trade, two or more is a multi-team trade; picks can belong to either side;
// pick conditions ride along as `pick_upgrades`.

// ── Rows from the API ───────────────────────────────────────────────────────
export function playerRows(players, ownerTeamId, ownerTeamName) {
  return (players || [])
    .map((p) => ({
      kind: 'player',
      id: String(p.player_id || p._id || p.id || ''),
      name: p.name,
      position: p.position || '—',
      team: p.team || p.nhl_team || '',
      ownerTeamId, ownerTeamName,
    }))
    .filter((p) => p.id);
}

export function pickRows(data, ownerTeamId, ownerTeamName) {
  const raw = Array.isArray(data) ? data : (data?.picks || data?.items || []);
  return raw
    .map((p) => ({
      kind: 'pick',
      id: String(p._id || p.pick_id || p.id || ''),
      year: p.year || p.pick_year,
      round: p.round || p.pick_round,
      from: p.original_team_name || p.from_team_name || null,
      ownerTeamId, ownerTeamName,
    }))
    .filter((p) => p.id);
}

export const pickLabel = (p) => `${p.year || ''} round ${p.round || '?'} pick${p.from ? ` (${p.from})` : ''}`.trim();
export const itemLabel = (a) => (a.kind === 'pick' ? pickLabel(a) : (a.name || 'Player'));
export const itemKey = (a) => `${a.kind}:${a.id}`;

// ── Selection ───────────────────────────────────────────────────────────────
// Where an asset goes by default: in a normal trade, to the other team; in a
// multi-team trade, to the first other team (the user can change it).
export function defaultRecipient(item, partnerIds) {
  return partnerIds.find((id) => id !== item.ownerTeamId) || null;
}

export function toggleItem(items, item, partnerIds) {
  const key = itemKey(item);
  return items.some((i) => itemKey(i) === key)
    ? items.filter((i) => itemKey(i) !== key)
    : [...items, { ...item, toTeamId: defaultRecipient(item, partnerIds) }];
}

export function setRecipient(items, key, toTeamId) {
  return items.map((i) => (itemKey(i) === key ? { ...i, toTeamId } : i));
}

// Removing a team from the trade removes what it owns and what was going to it.
export function dropTeam(items, teamId) {
  return items.filter((i) => i.ownerTeamId !== teamId && i.toTeamId !== teamId);
}

// After the team list changes, keep every asset pointed at a team that is still in the trade.
export function retarget(items, partnerIds) {
  return items.map((i) => (partnerIds.includes(i.toTeamId) && i.toTeamId !== i.ownerTeamId
    ? i : { ...i, toTeamId: defaultRecipient(i, partnerIds) }));
}

export const canSend = (items) => items.length > 0;

// ── Wire shapes ─────────────────────────────────────────────────────────────
const playerAsset = (a) => ({
  asset_type: 'player', player_id: String(a.id), player_name: a.name, position: a.position,
  nhl_team: a.team, salary_retained_pct: 0,
});
const pickAsset = (a) => ({
  asset_type: 'pick', pick_id: a.id || undefined,
  pick_year: Number(a.year) || undefined, pick_round: a.round ? String(a.round) : undefined,
});
const asset = (a) => (a.kind === 'pick' ? pickAsset(a) : playerAsset(a));
const stamp = (message, responseDeadline) => ({
  message: (message || '').trim() || undefined,
  response_deadline: responseDeadline || 'indefinite',
});

// A normal trade: what I own is offered, what they own is requested.
export function buildTrade({ leagueId, myTeamId, targetTeamId, items, message, responseDeadline, pickUpgrades = [] }) {
  return {
    league_id: leagueId,
    target_team_id: targetTeamId,
    assets_offered: items.filter((i) => i.ownerTeamId === myTeamId).map(asset),
    assets_requested: items.filter((i) => i.ownerTeamId !== myTeamId).map(asset),
    conditions: [],
    pick_upgrades: pickUpgrades,
    ...stamp(message, responseDeadline),
  };
}

export function buildCounter({ myTeamId, items, message, responseDeadline }) {
  return {
    action: 'counter',
    assets_offered: items.filter((i) => i.ownerTeamId === myTeamId).map(asset),
    assets_requested: items.filter((i) => i.ownerTeamId !== myTeamId).map(asset),
    ...stamp(message, responseDeadline),
  };
}

// Three or more teams: each team lists what it sends (with a destination) and receives.
export function buildMultiTrade({ leagueId, partnerIds, items, message, responseDeadline, pickUpgrades = [] }) {
  const parties = partnerIds.map((teamId) => {
    const sends = [];
    const receives = [];
    for (const i of items) {
      if (i.ownerTeamId === teamId) sends.push({ ...asset(i), to_team_id: i.toTeamId });
      if (i.toTeamId === teamId) {
        receives.push(i.kind === 'pick' ? pickAsset(i) : { asset_type: 'player', player_id: String(i.id) });
      }
    }
    return { team_id: teamId, sends, receives };
  });
  return { league_id: leagueId, parties, conditions: [], pick_upgrades: pickUpgrades, ...stamp(message, responseDeadline) };
}

// Wire shape of one side of an in-draft pick trade.
const wire = (a) => (a.kind === 'pick'
  ? { type: 'pick', pick_id: a.id, year: Number(a.year) || undefined, round: a.round ? Number(a.round) : undefined,
      original_team_name: a.from || undefined }
  : { type: 'player', player_id: String(a.id), player_name: a.name, position: a.position });

// Draft room: a two-team trade that includes a pick goes through the in-draft
// flow where the receiver must accept.
export function buildPickTrade({ myTeam, targetTeam, items, responseDeadline }) {
  return {
    proposer_team_id: myTeam.id,
    receiver_team_id: targetTeam.id,
    proposer_team_name: myTeam.name,
    receiver_team_name: targetTeam.name,
    proposer_assets: items.filter((i) => i.ownerTeamId === myTeam.id).map(wire),
    receiver_assets: items.filter((i) => i.ownerTeamId === targetTeam.id).map(wire),
    response_deadline: responseDeadline || 'indefinite',
  };
}

// Editing a pick trade: each side is whatever its team owns.
export function buildPickTradeEdit({ items, proposerTeamId, receiverTeamId, responseDeadline }) {
  return {
    proposer_assets: items.filter((a) => a.ownerTeamId === proposerTeamId).map(wire),
    receiver_assets: items.filter((a) => a.ownerTeamId === receiverTeamId).map(wire),
    response_deadline: responseDeadline || 'indefinite',
  };
}

// Rebuild items from a pick trade's wire assets so Edit opens prefilled.
export function itemsFromWire(assets, ownerTeamId, toTeamId) {
  return (assets || []).map((a) => (a.type === 'pick'
    ? { kind: 'pick', id: String(a.pick_id || `${a.year}-${a.round}-${ownerTeamId}`), year: a.year, round: a.round,
        from: a.original_team_name || null, ownerTeamId, toTeamId }
    : { kind: 'player', id: String(a.player_id), name: a.player_name, position: a.position, ownerTeamId, toTeamId }));
}

// Which route a finished trade takes, same rules as the web builder.
export function tradeRoute({ mode, inDraft, partnerCount, items }) {
  if (mode === 'editPick') return 'editPick';
  if (mode === 'counter') return 'counter';
  if (inDraft && partnerCount === 2 && items.some((i) => i.kind === 'pick')) return 'pickTrade';
  return partnerCount > 2 ? 'multi' : 'trade';
}

// ── Pick conditions (pick upgrades) ─────────────────────────────────────────
// Player stats are split by position: a skater is judged on skater stats, a
// goalie on goalie stats. Same lists as the web editor and the server.
export const SKATER_METRICS = [
  { category: 'goals', value: 'nhl_goals', label: 'NHL goals', defaultThreshold: 30 },
  { category: 'assists', value: 'nhl_assists', label: 'NHL assists', defaultThreshold: 40 },
  { category: 'points', value: 'nhl_points', label: 'NHL points (G+A)', defaultThreshold: 60 },
  { category: 'plus_minus', value: 'nhl_plus_minus', label: 'Plus/minus', defaultThreshold: 15 },
  { category: 'penalty_minutes', value: 'nhl_penalty_minutes', label: 'Penalty minutes', defaultThreshold: 50 },
  { category: 'power_play_goals', value: 'nhl_power_play_goals', label: 'Power-play goals', defaultThreshold: 10 },
  { category: 'power_play_points', value: 'nhl_power_play_points', label: 'Power-play points', defaultThreshold: 25 },
  { category: 'short_handed_goals', value: 'nhl_short_handed_goals', label: 'Short-handed goals', defaultThreshold: 2 },
  { category: 'short_handed_points', value: 'nhl_short_handed_points', label: 'Short-handed points', defaultThreshold: 5 },
  { category: 'game_winning_goals', value: 'nhl_game_winning_goals', label: 'Game-winning goals', defaultThreshold: 5 },
  { category: 'shots', value: 'nhl_shots', label: 'Shots on goal', defaultThreshold: 200 },
  { category: 'hits', value: 'nhl_hits', label: 'Hits', defaultThreshold: 100 },
  { category: 'blocked_shots', value: 'nhl_blocked_shots', label: 'Blocked shots', defaultThreshold: 80 },
  { category: 'faceoffs_won', value: 'nhl_faceoffs_won', label: 'Faceoffs won', defaultThreshold: 400 },
].map((m) => ({ ...m, bool: false }));
export const GOALIE_METRICS = [
  { category: 'wins', value: 'nhl_wins', label: 'Goalie wins', defaultThreshold: 30 },
  { category: 'losses', value: 'nhl_losses', label: 'Goalie losses', defaultThreshold: 20 },
  { category: 'saves', value: 'nhl_saves', label: 'Saves', defaultThreshold: 1500 },
  { category: 'goals_against', value: 'nhl_goals_against', label: 'Goals against', defaultThreshold: 150 },
  { category: 'shutouts', value: 'nhl_shutouts', label: 'Shutouts', defaultThreshold: 4 },
  { category: 'overtime_losses', value: 'nhl_overtime_losses', label: 'Overtime losses', defaultThreshold: 5 },
].map((m) => ({ ...m, bool: false }));
export const SHARED_PLAYER_METRICS = [
  { value: 'fantasy_points', label: 'Fantasy points (season)', bool: false, defaultThreshold: 200 },
  { value: 'live_fantasy_points', label: 'Fantasy points (live)', bool: false, defaultThreshold: 200 },
  { value: 'games_played', label: 'Games played', bool: false, defaultThreshold: 60 },
];
export const isGoalie = (position) => String(position || '').toUpperCase() === 'G';

// Stats a player can be judged on. `scoring` is the league's /scoring/config:
// stat metrics are limited to the categories the league tracks for that
// position group (all of them when unknown). With no player picked yet, only
// the stats that fit everyone are offered.
export function playerMetricsFor(position, scoring) {
  if (!position || position === '—') return SHARED_PLAYER_METRICS;
  const goalie = isGoalie(position);
  const all = goalie ? GOALIE_METRICS : SKATER_METRICS;
  const tracked = scoring && (goalie ? scoring.goalie_scoring : scoring.skater_scoring);
  const keys = tracked && typeof tracked === 'object' ? Object.keys(tracked) : null;
  return [...(keys ? all.filter((m) => keys.includes(m.category)) : all), ...SHARED_PLAYER_METRICS];
}
export const TEAM_METRICS = [
  { value: 'won_championship', label: 'wins the championship', bool: true, defaultThreshold: 1 },
  { value: 'won_conference', label: 'wins their conference', bool: true, defaultThreshold: 1 },
  { value: 'won_division', label: 'wins their division', bool: true, defaultThreshold: 1 },
  { value: 'made_playoffs', label: 'makes the playoffs', bool: true, defaultThreshold: 1 },
  { value: 'won_consolation', label: 'wins the consolation bracket', bool: true, defaultThreshold: 1 },
  { value: 'won_draft_lottery', label: 'wins the draft lottery', bool: true, defaultThreshold: 1 },
  { value: 'team_wins', label: 'team wins', bool: false, defaultThreshold: 8 },
  { value: 'team_losses', label: 'team losses', bool: false, defaultThreshold: 8 },
  { value: 'team_rank', label: 'team rank (lower = better)', bool: false, defaultThreshold: 6 },
  { value: 'team_points_for', label: 'team fantasy points-for', bool: false, defaultThreshold: 1500 },
];
export const PICK_METRICS = [{ value: 'pick_slot', label: 'pick lands in top-N slots', bool: false, defaultThreshold: 3 }];
export const UPGRADE_DIRECTIONS = [
  { value: 'upgrade', label: 'Upgrade the pick' },
  { value: 'downgrade', label: 'Downgrade the pick' },
  { value: 'add', label: 'Add a pick' },
  { value: 'remove', label: 'Remove a pick' },
];

export const metricsFor = (subjectType, position, scoring) => (
  subjectType === 'team' ? TEAM_METRICS : subjectType === 'pick' ? PICK_METRICS : playerMetricsFor(position, scoring));
export const metricMeta = (metric, subjectType, position, scoring) => (
  metricsFor(subjectType, position, scoring).find((o) => o.value === metric) || metricsFor(subjectType, position, scoring)[0]);

let rowSeq = 0;
// A new blank condition, with the same defaults as the web editor.
export function newUpgradeRow(direction, { myTeamId, firstPickId }) {
  const dir = UPGRADE_DIRECTIONS.some((d) => d.value === direction) ? direction : 'upgrade';
  return {
    id: `pu_${++rowSeq}`,
    direction: dir,
    action: dir === 'upgrade' || dir === 'downgrade' ? 'rewrite' : dir,
    subject_type: 'team', team_id: myTeamId || '', player_id: '',
    metric: 'won_championship', operator: 'eq', threshold: 1,
    pick_id: firstPickId || '',
    new_round: dir === 'upgrade' ? 1 : null, new_year: null,
    from_team_id: myTeamId || '', to_team_id: '',
  };
}

// Switching what the condition is about resets the metric to a sensible one.
export function changeSubject(row, subjectType, position, scoring) {
  const meta = metricsFor(subjectType, subjectType === 'player' ? position : undefined, scoring)[0];
  return {
    ...row, subject_type: subjectType, metric: meta.value, threshold: meta.defaultThreshold, operator: meta.bool ? 'eq' : 'gte',
    player_id: subjectType === 'player' ? row.player_id : '',
  };
}
export function changeMetric(row, metric, position, scoring) {
  const meta = metricMeta(metric, row.subject_type, position, scoring);
  return { ...row, metric, threshold: meta.defaultThreshold, operator: meta.bool ? 'eq' : row.operator === 'eq' ? 'gte' : row.operator };
}
// Picking a player: a skater and a goalie have different stats, so if the
// current metric doesn't fit the new player it resets to the first one that does.
export function changePlayer(row, playerId, position, scoring) {
  const list = metricsFor('player', position, scoring);
  const next = { ...row, player_id: playerId };
  if (list.some((o) => o.value === row.metric)) return next;
  return { ...next, metric: list[0].value, threshold: list[0].defaultThreshold, operator: 'gte' };
}

// Rows that are complete enough to send, in the wire shape the server reads.
export function upgradesOut(rows) {
  return rows
    .filter((r) => {
      if (!r.pick_id) return false;
      if (r.action === 'rewrite' && !r.new_round) return false;
      if ((r.action === 'add' || r.action === 'remove') && !r.to_team_id) return false;
      return r.subject_type === 'team' ? !!r.team_id : r.subject_type === 'pick' ? !!r.pick_id : !!r.player_id;
    })
    .map((r) => {
      const condition = {
        subject_type: r.subject_type, subject: 'offered', operator: r.operator || 'gte',
        metric: r.metric, threshold: Number(r.threshold ?? 1),
      };
      if (r.subject_type === 'team') condition.team_id = r.team_id;
      else if (r.subject_type === 'pick') condition.pick_id = r.pick_id;
      else condition.player_id = r.player_id;
      const out = { pick_id: r.pick_id, action: r.action || 'rewrite', condition };
      if (r.action === 'rewrite') {
        out.new_round = Number(r.new_round);
        out.new_year = r.new_year ? Number(r.new_year) : null;
      } else {
        out.from_team_id = r.from_team_id || null;
        out.to_team_id = r.to_team_id || null;
      }
      return out;
    });
}

// A condition row that cannot be sent yet, so the user is told instead of it silently dropping.
export const incompleteUpgrades = (rows) => rows.length - upgradesOut(rows).length;
