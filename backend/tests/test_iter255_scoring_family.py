"""Awards follow the league's scoring format: point output in points leagues, categories in category leagues."""
from routes.seasons import _build_season_trophies, _category_scores
from services.standings_rank import scoring_family


def test_scoring_family():
    assert scoring_family({"scoring_format": "points"}) == "points"
    assert scoring_family({"scoring_format": "h2h-points"}) == "points"
    assert scoring_family({"scoring_format": "h2h-categories"}) == "categories"
    assert scoring_family({"scoring_format": "h2h-each"}) == "categories"
    assert scoring_family({"scoring_format": "rotisserie"}) == "roto"
    assert scoring_family({}) == "points" and scoring_family(None) == "points"


def _player(pid, pos, **stats):
    return {"player_id": pid, "name": pid, "position": pos, "team": "X", "season_stats": stats}


def _snapshot(fmt):
    return {
        "season_year": 2026, "scoring_format": fmt, "champion_team_name": "A",
        "teams": [
            {"team_id": "a", "team_name": "A", "points_for": 900.0, "categories_won": 40, "roster": ["s1"]},
            {"team_id": "b", "team_name": "B", "points_for": 800.0, "categories_won": 70, "roster": ["s2", "g1"]},
        ],
        "players": [
            _player("s1", "C", points=90, goals=40, assists=50, shots=300, hits=20),
            _player("s2", "C", points=60, goals=15, assists=45, shots=250, hits=200),
            _player("g1", "G", wins=30, saves=1500, save_percentage=0.91, shutouts=3),
        ],
    }


def test_points_league_awards_by_points_scored():
    t = _build_season_trophies(_snapshot("h2h-points"), {"scoring_format": "h2h-points"})
    assert t["presidents_trophy"]["team_name"] == "A"
    assert t["season_mvp"]["player_id"] == "s1" and t["season_mvp"]["basis"] == "points"
    assert t["scoring_family"] == "points"


def test_category_league_awards_by_categories():
    league = {"scoring_format": "h2h-categories", "roto_categories": ["goals", "hits", "shots", "wins"]}
    t = _build_season_trophies(_snapshot("h2h-categories"), league)
    assert t["presidents_trophy"]["team_name"] == "B"          # most categories won, not most points
    assert t["season_mvp"]["player_id"] == "s2"                # supplies more of the league's categories
    assert t["season_mvp"]["basis"] == "categories"
    assert t["best_goalie"]["player_id"] == "g1"
    assert t["playoff_mvp"] is None and t["scoring_family"] == "categories"


def test_category_scores_ignore_categories_for_the_other_position():
    players = _snapshot("h2h-categories")["players"]
    scores = _category_scores(players, ["goals", "wins"])
    assert scores["s1"] == 100.0                 # only 'goals' applies to skaters, s1 leads it
    assert scores["g1"] == 100.0                 # only 'wins' applies to goalies


def test_nothing_to_award_president_when_no_output():
    snap = _snapshot("h2h-categories")
    for t in snap["teams"]:
        t["categories_won"], t["points_for"] = 0, 0.0
    assert _build_season_trophies(snap, {"scoring_format": "h2h-categories"})["presidents_trophy"] is None


def test_each_category_has_an_award(monkeypatch):
    import asyncio
    import routes.roto as roto
    from services.trophies import category_awards

    async def fake_totals(db, league_id, period, periods=None):
        return {"a": {"team_name": "A", "stats": {"goals": 50, "penalty_minutes": 80, "hits": 10}},
                "b": {"team_name": "B", "stats": {"goals": 40, "penalty_minutes": 60, "hits": 10}}}
    monkeypatch.setattr(roto, "_team_stat_totals", fake_totals)
    league = {"_id": "x", "roto_categories": ["goals", "penalty_minutes", "hits", "wins"]}
    awards = {a["category"]: a for a in asyncio.run(category_awards(None, league))}
    assert [w["team_name"] for w in awards["goals"]["winners"]] == ["A"]
    assert [w["team_name"] for w in awards["penalty_minutes"]["winners"]] == ["B"]   # fewer is better
    assert "hits" not in awards and "wins" not in awards                              # level / nobody scored


def test_category_winners_trophy_only_in_category_leagues():
    snap = _snapshot("h2h-each")
    snap["category_awards"] = [{"category": "goals", "label": "Goals (G)", "value": 50, "winners": [{"team_id": "a", "team_name": "A"}]}]
    league = {"scoring_format": "h2h-each"}
    assert _build_season_trophies(snap, league)["category_winners"][0]["label"] == "Goals (G)"
    assert _build_season_trophies(snap, {**league, "trophies_enabled": {"category_winners": False}})["category_winners"] == []
    snap["scoring_format"] = "h2h-points"
    assert _build_season_trophies(snap, {"scoring_format": "h2h-points"})["category_winners"] == []
