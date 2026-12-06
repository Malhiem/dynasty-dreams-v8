import { categoryRecordLabel, recordLabel } from '../src/lib/standingsRecord';

test('a points league row has only the matchup record', () => {
  const t = { wins: 5, losses: 3, category_record: null };
  expect(recordLabel(t)).toBe('5W-3L');
  expect(categoryRecordLabel(t)).toBeNull();
});

test('a category league row also shows categories won-lost-tied', () => {
  expect(categoryRecordLabel({ category_record: { wins: 31, losses: 12, ties: 7 } })).toBe('Cat 31-12-7');
});
