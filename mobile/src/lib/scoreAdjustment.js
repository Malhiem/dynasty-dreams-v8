// What the commissioner changed on a closed matchup, in plain words, and the
// request to change it. Same rules as the web dialog (see
// frontend/src/lovable/components/matchup/scoreAdjustmentText.ts) and the server
// (POST /matchups/{id}/score-adjustment).

export const categoryLabel = (key) =>
  String(key || '').replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

const signed = (n) => `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(n)}`;
export const num = (v) => (v === '' || v === '-' || v == null || Number.isNaN(Number(v)) ? 0 : Number(v));

export function describeEntry(entry, homeName, awayName) {
  const lines = [];
  if (entry?.home) lines.push(`${homeName} ${signed(entry.home)} pts`);
  if (entry?.away) lines.push(`${awayName} ${signed(entry.away)} pts`);
  const cat = entry?.category_adjustments;
  if (cat) {
    [['home', homeName], ['away', awayName]].forEach(([side, name]) => {
      Object.entries(cat.stats?.[side] || {}).forEach(([key, delta]) => {
        if (delta) lines.push(`${categoryLabel(key)}: ${name} ${signed(Number(delta))}`);
      });
    });
    Object.entries(cat.winners || {}).forEach(([key, who]) => {
      lines.push(`${categoryLabel(key)}: awarded to ${who === 'home' ? homeName : who === 'away' ? awayName : 'neither (tie)'}`);
    });
  }
  return lines.length ? lines : ['Adjustment removed'];
}

export const resultFor = (home, away, homeName, awayName) =>
  (home > away ? `${homeName} wins` : away > home ? `${awayName} wins` : 'Tie');

// Only the league's commissioner can change scores (the server does not accept co-commissioners here).
export const canAdjust = (league, userId, matchup) =>
  Boolean(userId) && league?.commissioner_id === userId && matchup?.status === 'completed';

export const isCategoryMatchup = (league, matchup) =>
  league?.scoring_format === 'h2h-categories' || (matchup?.category_results || []).length > 0;

// The stored scores already include the current adjustment, so preview from the base.
export function previewScores(matchup, homeAdj, awayAdj) {
  const cur = matchup?.intervention?.score_adjustments || {};
  const h = +(((matchup?.home_score || 0) - (cur.home || 0)) + num(homeAdj)).toFixed(1);
  const a = +(((matchup?.away_score || 0) - (cur.away || 0)) + num(awayAdj)).toFixed(1);
  return { home: h, away: a };
}

export function startingForm(matchup) {
  const info = matchup?.intervention || {};
  return {
    home: String(info.score_adjustments?.home || 0),
    away: String(info.score_adjustments?.away || 0),
    stats: { home: { ...(info.category_adjustments?.stats?.home || {}) }, away: { ...(info.category_adjustments?.stats?.away || {}) } },
    winners: { ...(info.category_adjustments?.winners || {}) },
    reason: '',
  };
}

const nonZero = (obj) => Object.fromEntries(Object.entries(obj).map(([k, v]) => [k, num(v)]).filter(([, v]) => v));

export function buildAdjustment(form, isCategories) {
  const reason = String(form.reason || '').trim();
  if (isCategories) {
    return {
      category_stat_adjustments: { home: nonZero(form.stats.home), away: nonZero(form.stats.away) },
      category_winners: Object.fromEntries(Object.entries(form.winners).filter(([, v]) => v)),
      reason,
    };
  }
  return { home_adjustment: num(form.home), away_adjustment: num(form.away), reason };
}

export const canSubmit = (form) => String(form.reason || '').trim().length >= 3;
