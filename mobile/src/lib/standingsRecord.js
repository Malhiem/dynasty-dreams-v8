// What a standings row shows for a team's record. Category leagues also have a category record.
export const recordLabel = (t) => `${t.wins}W-${t.losses}L`;

export const pointsLabel = (t) => (t && t.standings_points != null ? `${t.standings_points} pts` : null);

export const categoryRecordLabel = (t) => {
  const r = t && t.category_record;
  return r ? `Cat ${r.wins}-${r.losses}-${r.ties}` : null;
};

// Points scored (PF) show on a points league's row. A category league's points are the recorded stat
// points, hidden unless the manager turns them on.
export const showsPoints = (t, showCategoryPoints = false) => !(t && t.category_record) || showCategoryPoints;
