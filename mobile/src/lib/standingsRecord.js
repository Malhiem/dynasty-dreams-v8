// What a standings row shows for a team's record. Category leagues also have a category record.
export const recordLabel = (t) => `${t.wins}W-${t.losses}L`;

export const pointsLabel = (t) => (t && t.standings_points != null ? `${t.standings_points} pts` : null);

export const categoryRecordLabel = (t) => {
  const r = t && t.category_record;
  return r ? `Cat ${r.wins}-${r.losses}-${r.ties}` : null;
};
