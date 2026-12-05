"""Category record: rebuilt from closed matchup rows, so re-scores can't leave counters out of step."""
from services.category_record import tally
from services.standings_rank import rank_teams, scoring_family, uses_category_matchups


def _m(home, away, hw, aw, tied=None, n=5):
    results = [{"winner": home}] * hw + [{"winner": away}] * aw + [{"winner": None}] * (n - hw - aw)
    row = {"home_team_id": home, "away_team_id": away, "home_categories_won": hw,
           "away_categories_won": aw, "category_results": results}
    if tied is not None:
        row["categories_tied"] = tied
    return row


def test_tally_counts_wins_losses_and_ties_for_both_sides():
    rec = tally([_m("a", "b", 3, 1), _m("b", "a", 2, 2)])
    assert rec["a"] == {"category_wins": 5, "category_losses": 3, "category_ties": 2}
    assert rec["b"] == {"category_wins": 3, "category_losses": 5, "category_ties": 2}


def test_tally_uses_stored_ties_and_skips_rows_without_categories():
    rec = tally([_m("a", "b", 2, 2, tied=1), {"home_team_id": "a", "away_team_id": "b", "home_score": 5}])
    assert rec["a"]["category_ties"] == 1 and rec["a"]["category_wins"] == 2


def test_tally_is_a_pure_rebuild():
    rows = [_m("a", "b", 3, 2)]
    assert tally(rows) == tally(rows)                       # same rows, same record, however often it runs


def test_each_category_league_is_ranked_on_category_record():
    league = {"scoring_format": "h2h-each"}
    teams = [{"_id": "a", "wins": 5, "category_wins": 20}, {"_id": "b", "wins": 3, "category_wins": 30}]
    assert [t["_id"] for t in rank_teams(teams, None, league)] == ["b", "a"]
    assert [t["_id"] for t in rank_teams(teams, None, {"scoring_format": "h2h-categories"})] == ["a", "b"]


def test_formats():
    assert uses_category_matchups({"scoring_format": "h2h-each"}) and uses_category_matchups({"scoring_format": "h2h-categories"})
    assert not uses_category_matchups({"scoring_format": "h2h-points"})
    assert scoring_family({"scoring_format": "h2h-each"}) == "categories"
