const m = require('../src/lib/scoreAdjustment');

describe('plain-language lines', () => {
  test('points and category changes read clearly', () => {
    expect(m.describeEntry({ home: 3, away: -5 }, 'Home', 'Away')).toEqual(['Home +3 pts', 'Away −5 pts']);
    expect(m.describeEntry({ category_adjustments: { stats: { away: { hits: -20 } }, winners: { wins: 'home', goals: 'tie' } } }, 'Home', 'Away'))
      .toEqual(['Hits: Away −20', 'Wins: awarded to Home', 'Goals: awarded to neither (tie)']);
    expect(m.describeEntry({ home: 0, away: 0 }, 'H', 'A')).toEqual(['Adjustment removed']);
    expect(m.categoryLabel('power_play_points')).toBe('Power Play Points');
  });
});

describe('who can adjust', () => {
  const closed = { status: 'completed' };
  test('only the commissioner, only a closed week', () => {
    expect(m.canAdjust({ commissioner_id: 'c' }, 'c', closed)).toBe(true);
    expect(m.canAdjust({ commissioner_id: 'c' }, 'x', closed)).toBe(false);
    expect(m.canAdjust({ commissioner_id: 'c', co_commissioners: ['x'] }, 'x', closed)).toBe(false);   // the server refuses co-commissioners
    expect(m.canAdjust({ commissioner_id: 'c' }, 'c', { status: 'scheduled' })).toBe(false);
    expect(m.canAdjust({ commissioner_id: 'c' }, undefined, closed)).toBe(false);
  });
  test('a category matchup is recognised from the league or its results', () => {
    expect(m.isCategoryMatchup({ scoring_format: 'h2h-categories' }, {})).toBe(true);
    expect(m.isCategoryMatchup({}, { category_results: [{ category: 'hits' }] })).toBe(true);
    expect(m.isCategoryMatchup({ scoring_format: 'head_to_head' }, {})).toBe(false);
  });
});

describe('the request matches what the server accepts', () => {
  test('points leagues send numbers and a trimmed reason', () => {
    const form = { ...m.startingForm({}), home: '3', away: '-5.5', reason: '  Illegal lineup ' };
    expect(m.buildAdjustment(form, false)).toEqual({ home_adjustment: 3, away_adjustment: -5.5, reason: 'Illegal lineup' });
  });
  test('category leagues drop empty stat changes and unset awards', () => {
    const form = { ...m.startingForm({}), stats: { home: { goals: '', hits: '0' }, away: { hits: '-20' } }, winners: { wins: 'away', goals: '' }, reason: 'Penalty' };
    expect(m.buildAdjustment(form, true)).toEqual({
      category_stat_adjustments: { home: {}, away: { hits: -20 } }, category_winners: { wins: 'away' }, reason: 'Penalty',
    });
  });
  test('a reason of at least three characters is required', () => {
    expect(m.canSubmit({ reason: ' ab ' })).toBe(false);
    expect(m.canSubmit({ reason: 'abc' })).toBe(true);
  });
});

describe('editing starts from the current adjustment', () => {
  const matchup = { home_score: 105, away_score: 90, intervention: { score_adjustments: { home: 5, away: 0 },
    category_adjustments: { stats: { away: { hits: -20 } }, winners: { wins: 'home' } } } };
  test('the form is pre-filled and the preview is worked out from the base score', () => {
    const f = m.startingForm(matchup);
    expect(f.home).toBe('5');
    expect(f.stats.away).toEqual({ hits: -20 });
    expect(f.winners).toEqual({ wins: 'home' });
    expect(m.previewScores(matchup, '5', '0')).toEqual({ home: 105, away: 90 });       // unchanged
    expect(m.previewScores(matchup, '0', '20')).toEqual({ home: 100, away: 110 });     // removing +5, adding 20 to Away
    expect(m.resultFor(100, 110, 'Home', 'Away')).toBe('Away wins');
    expect(m.resultFor(100, 100, 'Home', 'Away')).toBe('Tie');
  });
});
