jest.mock('react-native', () => ({
  Alert: { alert: jest.fn() }, View: 'View', Text: 'Text', TouchableOpacity: 'TouchableOpacity',
  StyleSheet: { create: (s) => s },
}));
const m = require('../src/lib/tradeMaker');
const DeadlinePicker = require('../src/components/DeadlinePicker').default;
const { DEADLINE_OPTIONS } = require('../src/lib/tradeDeadline');

describe('mobile trade maker payloads match the web trade maker', () => {
  test('a proposal asks for their players and offers my players and picks', () => {
    expect(m.buildProposal({
      leagueId: 'L', targetTeamId: 'T', theirPlayerIds: ['p1'], myPlayerIds: ['p2'], myPickIds: ['k1'],
      message: '  hi  ', responseDeadline: '4h',
    })).toEqual({
      league_id: 'L', target_team_id: 'T',
      assets_requested: [{ asset_type: 'player', player_id: 'p1' }],
      assets_offered: [{ asset_type: 'player', player_id: 'p2' }, { asset_type: 'pick', pick_id: 'k1' }],
      message: 'hi', response_deadline: '4h',
    });
  });

  test('no deadline chosen means indefinite, and an empty message is left out', () => {
    const p = m.buildProposal({ leagueId: 'L', targetTeamId: 'T', theirPlayerIds: ['p1'], message: '   ' });
    expect(p.response_deadline).toBe('indefinite');
    expect(p.message).toBeUndefined();
  });

  test('a counter is a respond action with the new assets and deadline', () => {
    expect(m.buildCounter({ theirPlayerIds: ['p1'], myPickIds: ['k1'], responseDeadline: '1w' })).toEqual({
      action: 'counter',
      assets_requested: [{ asset_type: 'player', player_id: 'p1' }],
      assets_offered: [{ asset_type: 'pick', pick_id: 'k1' }],
      message: undefined, response_deadline: '1w',
    });
  });

  test('editing a pick trade splits assets by the team that owns them', () => {
    const selected = [
      { kind: 'pick', id: 'k1', year: 2030, round: 1, ownerTeamId: 'A' },
      { kind: 'player', id: 'p9', name: 'X', position: 'C', ownerTeamId: 'B' },
    ];
    expect(m.buildPickTradeEdit({ selected, proposerTeamId: 'A', receiverTeamId: 'B', responseDeadline: '30m' })).toEqual({
      proposer_assets: [{ type: 'pick', pick_id: 'k1', year: 2030, round: 1 }],
      receiver_assets: [{ type: 'player', player_id: 'p9', player_name: 'X', position: 'C' }],
      response_deadline: '30m',
    });
  });

  test('edit opens prefilled from the trade as the server sent it', () => {
    const sel = m.selectionFromWire([{ type: 'pick', pick_id: 'k1', year: 2030, round: 1 }, { type: 'player', player_id: 7, player_name: 'Y' }], 'A');
    expect(sel.map((a) => [a.kind, a.id, a.ownerTeamId])).toEqual([['pick', 'k1', 'A'], ['player', '7', 'A']]);
  });

  test('roster and pick rows accept the API shapes the web accepts', () => {
    expect(m.playerRows([{ player_id: 'a', name: 'N', nhl_team: 'TOR' }, { name: 'no id' }]))
      .toEqual([{ id: 'a', name: 'N', position: '—', team: 'TOR' }]);
    expect(m.pickRows({ picks: [{ _id: 'k', year: 2027, round: 2, original_team_name: 'Bears' }] }))
      .toEqual([{ id: 'k', year: 2027, round: 2, from: 'Bears' }]);
    expect(m.pickRows([{ pick_id: 'z', pick_year: 2028, pick_round: 3 }])[0]).toMatchObject({ id: 'z', year: 2028, round: 3 });
    expect(m.pickLabel({ year: 2027, round: 2, from: 'Bears' })).toBe('2027 round 2 pick (Bears)');
    expect(m.toggleId(['a'], 'b')).toEqual(['a', 'b']);
    expect(m.toggleId(['a', 'b'], 'a')).toEqual(['b']);
    expect(m.canSend({ offered: 0, requested: 0 })).toBe(false);
    expect(m.canSend({ offered: 1, requested: 0 })).toBe(true);
  });

  test('the picker offers all twelve deadlines and marks the chosen one', () => {
    const onChange = jest.fn();
    const tree = DeadlinePicker({ value: '2h', onChange });
    const chips = [];
    const walk = (n) => { if (!n || typeof n !== 'object') return; if (n.props?.testID?.startsWith('deadline-') && n.props.testID !== 'deadline-picker') chips.push(n); [].concat(n.props?.children || []).forEach(walk); };
    walk(tree);
    expect(chips.map((c) => c.props.testID.replace('deadline-', ''))).toEqual(DEADLINE_OPTIONS.map((o) => o.value));
    expect(chips.filter((c) => c.props.accessibilityState.selected).map((c) => c.props.testID)).toEqual(['deadline-2h']);
    chips[0].props.onPress();
    expect(onChange).toHaveBeenCalledWith('30m');
    // nothing chosen yet shows Indefinite as selected
    const none = DeadlinePicker({ value: undefined, onChange }); const c2 = []; 
    const w2 = (n) => { if (!n || typeof n !== 'object') return; if (n.props?.accessibilityState?.selected) c2.push(n.props.testID); [].concat(n.props?.children || []).forEach(w2); };
    w2(none);
    expect(c2).toEqual(['deadline-indefinite']);
  });
});
