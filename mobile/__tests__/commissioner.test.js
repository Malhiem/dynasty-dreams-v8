const c = require('../src/lib/commissioner');

describe('who gets commissioner mode', () => {
  const league = { commissioner_id: 'boss', co_commissioners: ['deputy'], admin_ids: ['aide'] };
  test('commissioner, co-commissioner, league admin and platform admin', () => {
    for (const id of ['boss', 'deputy', 'aide']) expect(c.isLeagueManager(league, { id })).toBe(true);
    expect(c.isLeagueManager(league, { id: 'x', role: 'admin' })).toBe(true);
    expect(c.isLeagueManager(league, { id: 'x', roles: ['admin'] })).toBe(true);
  });
  test('team owners and strangers do not', () => {
    expect(c.isLeagueManager(league, { id: 'owner' })).toBe(false);
    expect(c.isLeagueManager(league, null)).toBe(false);
    expect(c.isLeagueManager({}, { id: undefined })).toBe(false);
  });
});

describe('lineup moves', () => {
  const league = { ir_slots: 2, ir_plus_slots: 0, taxi_squad_size: 0, minors_spots: 3 };
  test('offers only places the league has and not where the player already is', () => {
    expect(c.moveTargets(league, { roster_section: 'bench' }).map((t) => t.key)).toEqual(['starter', 'ir', 'minors']);
    expect(c.moveTargets(league, { roster_section: 'forward' }).map((t) => t.key)).toEqual(['bench', 'ir', 'minors']);
    expect(c.moveTargets({}, { roster_section: 'active' }).map((t) => t.key)).toEqual(['starter', 'bench']);
  });
  test('starters sit in their position section', () => {
    expect(c.targetSection('starter', 'G')).toBe('goalie');
    expect(c.targetSection('starter', 'D')).toBe('defense');
    expect(c.targetSection('starter', 'LW')).toBe('forward');
    expect(c.targetSection('ir', 'C')).toBe('ir');
  });
  test('the saved lineup keeps everyone else and changes only the moved player', () => {
    const lineup = { a: { section: 'bench', slot: 'C' }, b: { section: 'forward', slot: 'LW' } };
    expect(c.movedLineup(lineup, { player_id: 'a', position: 'C' }, 'starter')).toEqual({ a: { section: 'forward', slot: 'C' }, b: { section: 'forward', slot: 'LW' } });
    expect(c.movedLineup(null, { player_id: 'z', position: 'G' }, 'ir')).toEqual({ z: { section: 'ir', slot: 'G' } });
    expect(lineup.a.section).toBe('bench'); // not mutated
  });
  test('section names', () => {
    expect(c.sectionLabel('goalie')).toBe('Starting lineup');
    expect(c.sectionLabel('ir')).toBe('Injured reserve');
    expect(c.sectionLabel(undefined)).toBe('Roster');
  });
});

describe('commissioner trade decisions', () => {
  const t = (status, extra) => ({ status, proposer_team_id: 'A', target_team_id: 'B', ...extra });
  test('only a trade in review can be cancelled; one held at the threshold can also be let through', () => {
    expect(c.decisionsFor(t('pending'))).toEqual(['cancel']);
    expect(c.decisionsFor(t('pending', { veto_review: { status: 'awaiting_commissioner' } }))).toEqual(['allow', 'cancel']);
    expect(c.decisionsFor(t('proposed'))).toEqual([]);   // a commissioner cannot accept for a team
  });
  test('finds a team’s open trades across proposer, recipient and parties', () => {
    const trades = [t('pending'), { status: 'pending', proposer_team_id: 'C', target_team_id: 'D', parties: [{ team_id: 'A' }] }, { status: 'pending', proposer_team_id: 'C', target_team_id: 'D' }];
    expect(c.teamTrades(trades, 'A')).toHaveLength(2);
    expect(c.teamTrades(trades, 'Z')).toHaveLength(0);
  });
  test('wording', () => {
    expect(c.tradeSummary({ assets_offered: [{ player_name: 'X' }], assets_requested: [{ player_name: 'Y' }] })).toBe('X for Y');
    expect(c.tradeSummary({})).toBe('Picks / FAAB');
    expect(c.tradeStatusLine(t('proposed'))).toMatch(/no commissioner action/);
  });
});

describe('server calls', () => {
  const api = () => ({ get: jest.fn().mockResolvedValue({ data: { lineup: { a: { section: 'bench', slot: 'C' } } } }), post: jest.fn().mockResolvedValue({ data: { warnings: [{ message: 'Only 2 GP' }] } }) });
  test('a move saves the whole lineup and returns the server warnings', async () => {
    const a = api();
    const warnings = await c.saveMovedPlayer(a, 'T1', { player_id: 'a', position: 'C' }, 'ir');
    expect(a.post).toHaveBeenCalledWith('/teams/T1/lineup', { lineup: { a: { section: 'ir', slot: 'C' } } });
    expect(warnings).toEqual(['Only 2 GP']);
  });
  test('drop and add say they are commissioner actions only for another team', async () => {
    const a = api();
    await c.dropPlayer(a, 'T1', 7, false);
    await c.addPlayer(a, 'T1', 8, false);
    await c.dropPlayer(a, 'T1', 9, true);
    expect(a.post.mock.calls).toEqual([
      ['/roster/T1/drop', { player_id: '7', as_commissioner: true }],
      ['/roster/T1/add', { player_id: '8', as_commissioner: true }],
      ['/roster/T1/drop', { player_id: '9' }],
    ]);
  });
});
