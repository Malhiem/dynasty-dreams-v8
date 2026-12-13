const tb = require('../src/lib/tradeBlock');

const player = (id, team, pts = 0) => ({ _id: `i${id}`, item_type: 'player', player_id: id, team_id: team, team_name: `T${team}`, fantasy_points: pts });
const pick = (id, team, year, round) => ({ _id: `k${id}`, item_type: 'pick', pick_id: id, team_id: team, team_name: `T${team}`, pick_year: year, pick_round: round });

describe('what is already on the block', () => {
  const items = [player('p1', 'A'), pick('k1', 'A', 2027, '1'), player('p1', 'B')];
  test('finds a listing for the right team only', () => {
    expect(tb.listingFor(items, 'A', 'player', 'p1')._id).toBe('ip1');
    expect(tb.listingFor(items, 'B', 'pick', 'k1')).toBeNull();
    expect(tb.listingFor(items, 'A', 'pick', 'k1')._id).toBe('kk1');
  });
  test('ids compare as strings', () => {
    expect([...tb.listedIds([{ item_type: 'player', player_id: 7, team_id: 'A' }], 'A', 'player')]).toEqual(['7']);
  });
});

test('the listing sent to the server carries the league and team and only the matching id', () => {
  expect(tb.listingBody('player', 9, { leagueId: 'L', teamId: 'A' })).toEqual({ item_type: 'player', league_id: 'L', team_id: 'A', looking_for: [], player_id: '9' });
  expect(tb.listingBody('pick', 'k', { leagueId: 'L', teamId: 'A' })).toEqual({ item_type: 'pick', league_id: 'L', team_id: 'A', looking_for: [], pick_id: 'k' });
});

describe('pick names', () => {
  test('year, round and where it came from', () => {
    expect(tb.pickName({ year: 2027, round: 1 })).toBe('2027 · Round 1');
    expect(tb.pickName({ year: 2028, round: '2nd', from: 'Rival' })).toBe('2028 · Round 2 · from Rival');
    expect(tb.listedPickName({ item_type: 'pick', pick_year: 2027, pick_round: '3' })).toBe('2027 · Round 3');
    expect(tb.listedPickName({ item_type: 'pick', name: 'Saved' })).toBe('Saved');
  });
});

describe('the league trade block by team', () => {
  const items = [player('a', 'B', 5), player('b', 'A', 1), player('c', 'A', 9), pick('x', 'A', 2028, '1'), pick('y', 'A', 2027, '2'), pick('z', 'A', 2027, '1')];
  test('your team first, then A–Z, players by fantasy points and picks by year then round', () => {
    const g = tb.groupByTeam(items, 'B');
    expect(g.map((t) => t.name)).toEqual(['TB', 'TA']);
    expect(g[0].mine).toBe(true);
    expect(g[1].players.map((p) => p.player_id)).toEqual(['c', 'b']);
    expect(g[1].picks.map((p) => p.pick_id)).toEqual(['z', 'y', 'x']);
  });
  test('an empty block gives no teams', () => expect(tb.groupByTeam([], 'A')).toEqual([]));
});

describe('retention wording', () => {
  test('a retained player line', () => {
    expect(tb.retainedLine({ player_name: 'Mine', pct: 50, amount: 2_500_000, traded_to_team_name: 'Rival', season_year: 2026 }))
      .toBe('Mine · 50% kept · $2.5M · now with Rival · 2026');
  });
  test('headline says when nothing has been retained', () => {
    expect(tb.retentionHeadline({ retained: [] })).toBe('No salary retained');
    expect(tb.retentionHeadline({ retained: [{}], retained_total: 2_500_000, slots_used: 1, slots_total: 3 })).toBe('$2.5M retained on 1 player · slots 1/3');
  });
});
