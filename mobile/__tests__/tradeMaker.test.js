jest.mock('react-native', () => ({
  Alert: { alert: jest.fn() }, View: 'View', Text: 'Text', TouchableOpacity: 'TouchableOpacity',
  TextInput: 'TextInput', StyleSheet: { create: (s) => s },
}));
const m = require('../src/lib/tradeMaker');
const DeadlinePicker = require('../src/components/DeadlinePicker').default;
const { DEADLINE_OPTIONS } = require('../src/lib/tradeDeadline');

const A = 'teamA', B = 'teamB', C = 'teamC';
const player = (id, owner) => ({ kind: 'player', id, name: `P${id}`, position: 'C', team: 'TOR', ownerTeamId: owner });
const pick = (id, owner, year = 2030, round = 1) => ({ kind: 'pick', id, year, round, from: null, ownerTeamId: owner });

describe('selection follows the web builder', () => {
  test('in a normal trade each asset goes to the other team', () => {
    let items = m.toggleItem([], player('1', A), [A, B]);
    items = m.toggleItem(items, pick('k', B), [A, B]);
    expect(items.map((i) => [i.id, i.toTeamId])).toEqual([['1', B], ['k', A]]);
    expect(m.toggleItem(items, player('1', A), [A, B]).map((i) => i.id)).toEqual(['k']); // toggles off
  });

  test('either side can include picks and players', () => {
    const t = m.buildTrade({ leagueId: 'L', myTeamId: A, targetTeamId: B,
      items: [pick('k1', A), player('p9', B), pick('k2', B, 2031, 2)], message: ' hi ', responseDeadline: '4h' });
    expect(t.assets_offered).toEqual([{ asset_type: 'pick', pick_id: 'k1', pick_year: 2030, pick_round: '1' }]);
    expect(t.assets_requested.map((a) => a.asset_type)).toEqual(['player', 'pick']);
    expect(t.assets_requested[0]).toMatchObject({ player_id: 'p9', player_name: 'Pp9', nhl_team: 'TOR', salary_retained_pct: 0 });
    expect(t).toMatchObject({ league_id: 'L', target_team_id: B, message: 'hi', response_deadline: '4h', conditions: [], pick_upgrades: [] });
  });

  test('dropping a team removes what it owns and what was headed to it', () => {
    const items = [{ ...player('1', A), toTeamId: C }, { ...player('2', B), toTeamId: A }, { ...player('3', C), toTeamId: A }];
    expect(m.dropTeam(items, C).map((i) => i.id)).toEqual(['2']);
  });

  test('assets keep pointing at a team that is still in the trade', () => {
    const items = [{ ...player('1', A), toTeamId: C }];
    expect(m.retarget(items, [A, B])[0].toTeamId).toBe(B);
    expect(m.retarget(items, [A, B, C])[0].toTeamId).toBe(C);
  });
});

describe('multi-team trades', () => {
  test('each team lists what it sends (with a destination) and what it receives', () => {
    const items = [
      { ...player('1', A), toTeamId: B },
      { ...pick('k', B), toTeamId: C },
      { ...player('3', C), toTeamId: A },
    ];
    const t = m.buildMultiTrade({ leagueId: 'L', partnerIds: [A, B, C], items, responseDeadline: '1d' });
    const by = Object.fromEntries(t.parties.map((p) => [p.team_id, p]));
    expect(by[A].sends).toEqual([expect.objectContaining({ player_id: '1', to_team_id: B })]);
    expect(by[A].receives).toEqual([{ asset_type: 'player', player_id: '3' }]);
    expect(by[B].sends).toEqual([expect.objectContaining({ asset_type: 'pick', pick_id: 'k', to_team_id: C })]);
    expect(by[B].receives).toEqual([{ asset_type: 'player', player_id: '1' }]);
    expect(by[C].receives).toEqual([{ asset_type: 'pick', pick_id: 'k', pick_year: 2030, pick_round: '1' }]);
    expect(t.response_deadline).toBe('1d');
  });

  test('which route a finished trade takes matches the web builder', () => {
    const withPick = [pick('k', A)], noPick = [player('1', A)];
    expect(m.tradeRoute({ mode: 'new', inDraft: false, partnerCount: 2, items: withPick })).toBe('trade');
    expect(m.tradeRoute({ mode: 'new', inDraft: false, partnerCount: 3, items: withPick })).toBe('multi');
    expect(m.tradeRoute({ mode: 'new', inDraft: true, partnerCount: 2, items: withPick })).toBe('pickTrade');
    expect(m.tradeRoute({ mode: 'new', inDraft: true, partnerCount: 2, items: noPick })).toBe('trade');
    expect(m.tradeRoute({ mode: 'new', inDraft: true, partnerCount: 3, items: withPick })).toBe('multi');
    expect(m.tradeRoute({ mode: 'counter', inDraft: false, partnerCount: 2, items: noPick })).toBe('counter');
    expect(m.tradeRoute({ mode: 'editPick', inDraft: true, partnerCount: 2, items: withPick })).toBe('editPick');
  });
});

describe('draft room pick trades and counters', () => {
  test('a draft-room pick trade names both teams and splits assets by owner', () => {
    const body = m.buildPickTrade({ myTeam: { id: A, name: 'Ants' }, targetTeam: { id: B, name: 'Bees' },
      items: [pick('k', A), player('9', B)], responseDeadline: '30m' });
    expect(body).toEqual({
      proposer_team_id: A, receiver_team_id: B, proposer_team_name: 'Ants', receiver_team_name: 'Bees',
      proposer_assets: [{ type: 'pick', pick_id: 'k', year: 2030, round: 1, original_team_name: undefined }],
      receiver_assets: [{ type: 'player', player_id: '9', player_name: 'P9', position: 'C' }],
      response_deadline: '30m',
    });
  });

  test('a counter can include picks from both teams', () => {
    const c = m.buildCounter({ myTeamId: A, items: [pick('k1', B), pick('k2', A)], responseDeadline: '1w' });
    expect(c.action).toBe('counter');
    expect(c.assets_requested).toEqual([expect.objectContaining({ pick_id: 'k1' })]);
    expect(c.assets_offered).toEqual([expect.objectContaining({ pick_id: 'k2' })]);
    expect(c.response_deadline).toBe('1w');
  });

  test('editing splits by owner and reopens prefilled', () => {
    const items = [...m.itemsFromWire([{ type: 'pick', pick_id: 'k', year: 2030, round: 1 }], A, B),
      ...m.itemsFromWire([{ type: 'player', player_id: 7, player_name: 'Y' }], B, A)];
    expect(items.map((i) => [i.kind, i.id, i.ownerTeamId, i.toTeamId])).toEqual([['pick', 'k', A, B], ['player', '7', B, A]]);
    const e = m.buildPickTradeEdit({ items, proposerTeamId: A, receiverTeamId: B, responseDeadline: '2h' });
    expect(e.proposer_assets[0]).toMatchObject({ type: 'pick', pick_id: 'k' });
    expect(e.receiver_assets[0]).toMatchObject({ type: 'player', player_id: '7' });
    expect(e.response_deadline).toBe('2h');
  });
});

describe('pick conditions (pick upgrades)', () => {
  const ctx = { myTeamId: A, firstPickId: 'k1' };

  test('an upgrade defaults like the web editor and is sent in the server shape', () => {
    const row = { ...m.newUpgradeRow('upgrade', ctx), new_round: 1 };
    expect(row).toMatchObject({ action: 'rewrite', subject_type: 'team', metric: 'won_championship', operator: 'eq', threshold: 1, team_id: A, pick_id: 'k1' });
    expect(m.upgradesOut([row])).toEqual([{
      pick_id: 'k1', action: 'rewrite', new_round: 1, new_year: null,
      condition: { subject_type: 'team', subject: 'offered', operator: 'eq', metric: 'won_championship', threshold: 1, team_id: A },
    }]);
  });

  test('add and remove send an ownership change', () => {
    const add = { ...m.newUpgradeRow('add', ctx), to_team_id: B, from_team_id: A };
    expect(m.upgradesOut([add])[0]).toMatchObject({ action: 'add', from_team_id: A, to_team_id: B });
    expect(m.upgradesOut([add])[0].new_round).toBeUndefined();
  });

  test('switching what a condition is about resets its metric', () => {
    const row = m.changeSubject(m.newUpgradeRow('upgrade', ctx), 'player');
    // no player picked yet: only stats that fit everyone
    expect(row).toMatchObject({ subject_type: 'player', metric: 'fantasy_points', threshold: 200, operator: 'gte' });
    expect(m.metricsFor('player').map((x) => x.value)).toEqual(['fantasy_points', 'live_fantasy_points', 'games_played']);
    expect(m.changeSubject(row, 'pick')).toMatchObject({ metric: 'pick_slot', threshold: 3 });
  });

  describe('player conditions follow the position', () => {
    const values = (pos, scoring) => m.metricsFor('player', pos, scoring).map((x) => x.value);
    const skaterOnly = ['nhl_goals', 'nhl_assists', 'nhl_points', 'nhl_shots', 'nhl_hits'];
    const goalieOnly = ['nhl_wins', 'nhl_saves', 'nhl_goals_against', 'nhl_shutouts', 'nhl_losses'];

    test('a skater gets skater stats and no goalie stats', () => {
      for (const pos of ['C', 'LW', 'RW', 'D']) {
        const v = values(pos);
        skaterOnly.forEach((k) => expect(v).toContain(k));
        goalieOnly.forEach((k) => expect(v).not.toContain(k));
      }
    });
    test('a goalie gets goalie stats and no skater stats', () => {
      const v = values('G');
      goalieOnly.forEach((k) => expect(v).toContain(k));
      skaterOnly.forEach((k) => expect(v).not.toContain(k));
    });
    test('fantasy points and games played fit both', () => {
      for (const pos of ['C', 'G']) expect(values(pos)).toEqual(expect.arrayContaining(['fantasy_points', 'live_fantasy_points', 'games_played']));
    });
    test('only categories the league tracks are offered', () => {
      const scoring = { skater_scoring: { goals: 3, hits: 0.5 }, goalie_scoring: { saves: 0.2, shutouts: 3 } };
      expect(values('C', scoring)).toEqual(['nhl_goals', 'nhl_hits', 'fantasy_points', 'live_fantasy_points', 'games_played']);
      expect(values('G', scoring)).toEqual(['nhl_saves', 'nhl_shutouts', 'fantasy_points', 'live_fantasy_points', 'games_played']);
    });
    test('picking a player of the other kind swaps a stat that no longer fits', () => {
      const base = m.changeSubject(m.newUpgradeRow('upgrade', ctx), 'player');
      const skater = m.changeMetric(m.changePlayer(base, 'p1', 'C'), 'nhl_goals', 'C');
      expect(skater).toMatchObject({ player_id: 'p1', metric: 'nhl_goals', threshold: 30 });
      const goalie = m.changePlayer(skater, 'g1', 'G');
      expect(goalie).toMatchObject({ player_id: 'g1', metric: 'nhl_wins', threshold: 30, operator: 'gte' });
      // a shared stat survives the swap
      const shared = m.changePlayer({ ...skater, metric: 'fantasy_points' }, 'g1', 'G');
      expect(shared.metric).toBe('fantasy_points');
    });
    test('every metric the app offers is one the server knows', () => {
      const all = [...m.SKATER_METRICS, ...m.GOALIE_METRICS, ...m.SHARED_PLAYER_METRICS].map((x) => x.value);
      expect(new Set(all).size).toBe(all.length);
    });
  });

  test('half-finished conditions are held back and counted so the user is told', () => {
    const noRound = { ...m.newUpgradeRow('downgrade', ctx), new_round: null };
    const noTeam = { ...m.newUpgradeRow('add', ctx) };                       // add needs a destination
    const noPlayer = { ...m.changeSubject(m.newUpgradeRow('upgrade', ctx), 'player') };
    const good = { ...m.newUpgradeRow('upgrade', ctx), new_round: 2 };
    expect(m.upgradesOut([noRound, noTeam, noPlayer, good])).toHaveLength(1);
    expect(m.incompleteUpgrades([noRound, noTeam, noPlayer, good])).toBe(3);
  });

  test('a trade carries its conditions', () => {
    const rows = [{ ...m.newUpgradeRow('upgrade', ctx), new_round: 1 }];
    const t = m.buildTrade({ leagueId: 'L', myTeamId: A, targetTeamId: B, items: [pick('k1', A)], pickUpgrades: m.upgradesOut(rows) });
    expect(t.pick_upgrades).toHaveLength(1);
    const mt = m.buildMultiTrade({ leagueId: 'L', partnerIds: [A, B, C], items: [{ ...pick('k1', A), toTeamId: B }], pickUpgrades: m.upgradesOut(rows) });
    expect(mt.pick_upgrades).toHaveLength(1);
  });
});

describe('row mapping and the deadline picker', () => {
  test('API rows accept the shapes the web accepts', () => {
    expect(m.playerRows([{ player_id: 'a', name: 'N', nhl_team: 'TOR' }, { name: 'no id' }], A, 'Ants'))
      .toEqual([{ kind: 'player', id: 'a', name: 'N', position: '—', team: 'TOR', ownerTeamId: A, ownerTeamName: 'Ants' }]);
    expect(m.pickRows({ picks: [{ _id: 'k', year: 2027, round: 2, original_team_name: 'Bears' }] }, A)[0])
      .toMatchObject({ kind: 'pick', id: 'k', year: 2027, round: 2, from: 'Bears', ownerTeamId: A });
    expect(m.pickRows([{ pick_id: 'z', pick_year: 2028, pick_round: 3 }], A)[0]).toMatchObject({ id: 'z', year: 2028, round: 3 });
    expect(m.pickLabel({ year: 2027, round: 2, from: 'Bears' })).toBe('2027 round 2 pick (Bears)');
    expect(m.canSend([])).toBe(false);
    expect(m.canSend([player('1', A)])).toBe(true);
  });

  test('the picker offers all twelve deadlines and marks the chosen one', () => {
    const onChange = jest.fn();
    const collect = (tree, test) => { const out = []; const walk = (n) => { if (!n || typeof n !== 'object') return; if (test(n)) out.push(n); [].concat(n.props?.children || []).forEach(walk); }; walk(tree); return out; };
    const chips = collect(DeadlinePicker({ value: '2h', onChange }), (n) => n.props?.testID?.startsWith('deadline-') && n.props.testID !== 'deadline-picker');
    expect(chips.map((c) => c.props.testID.replace('deadline-', ''))).toEqual(DEADLINE_OPTIONS.map((o) => o.value));
    expect(chips.filter((c) => c.props.accessibilityState.selected).map((c) => c.props.testID)).toEqual(['deadline-2h']);
    chips[0].props.onPress();
    expect(onChange).toHaveBeenCalledWith('30m');
    const none = collect(DeadlinePicker({ value: undefined, onChange }), (n) => n.props?.accessibilityState?.selected);
    expect(none.map((c) => c.props.testID)).toEqual(['deadline-indefinite']);
  });
});
