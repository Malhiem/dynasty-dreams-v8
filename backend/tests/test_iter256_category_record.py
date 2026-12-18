from security_http_fixtures import security_db, security_users  # noqa: F401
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


def test_standings_basis_comes_from_the_scoring_format():
    from services.standings_rank import standings_basis
    assert standings_basis({"scoring_format": "h2h-each"}) == "category_record"
    assert standings_basis({"scoring_format": "h2h-categories"}) == "matchup_record"
    assert standings_basis({"scoring_format": "h2h-points"}) == "matchup_record"
    assert standings_basis({"scoring_format": "h2h-categories", "standings_basis": "category_record"}) == "matchup_record"   # no longer a setting


def test_ranking_follows_the_scoring_format():
    teams = [{"_id": "a", "wins": 5, "losses": 1, "category_wins": 20, "category_losses": 30},
             {"_id": "b", "wins": 3, "losses": 3, "category_wins": 30, "category_losses": 20}]
    assert [t["_id"] for t in rank_teams(teams, None, {"scoring_format": "h2h-each"})] == ["b", "a"]          # categories won
    assert [t["_id"] for t in rank_teams(teams, None, {"scoring_format": "h2h-categories"})] == ["a", "b"]    # weekly wins


def test_standings_show_the_category_record_and_follow_the_chosen_basis(security_db, security_users):
    import os
    import requests
    from bson import ObjectId
    owner = security_users()
    lid, a, b = ObjectId(), ObjectId(), ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t256", "commissioner_id": owner["id"], "season": "2026-27",
                                    "scoring_format": "h2h-categories"})
    # A beat B on matchups (1-0) but B took more categories in total (b: 7 of 10 over two weeks vs a: 3).
    security_db.teams.insert_many([
        {"_id": a, "league_id": str(lid), "name": "A", "wins": 1, "losses": 0, "ties": 0, "points_for": 10, "owner_id": owner["id"]},
        {"_id": b, "league_id": str(lid), "name": "B", "wins": 0, "losses": 1, "ties": 0, "points_for": 20},
    ])
    row = lambda hw, aw, week: {"league_id": str(lid), "week": week, "status": "completed", "home_team_id": str(a),
                                "away_team_id": str(b), "home_categories_won": hw, "away_categories_won": aw,
                                "category_results": [{"winner": str(a)}] * hw + [{"winner": str(b)}] * aw}
    security_db.matchups.insert_many([row(3, 2, 1), row(0, 5, 2)])
    base = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api/leagues/{lid}"
    try:
        r = requests.get(base + "/standings", headers=owner["headers"]).json()
        assert r["standings_basis"] == "matchup_record" and [t["team_name"] for t in r["standings"]] == ["A", "B"]
        assert requests.put(base, json={"scoring_format": "h2h-each"}, headers=owner["headers"]).status_code == 200
        r = requests.get(base + "/standings", headers=owner["headers"]).json()
        assert [t["team_name"] for t in r["standings"]] == ["B", "A"]
        by = {t["team_name"]: t["category_record"] for t in r["standings"]}
        assert by["A"] == {"wins": 3, "losses": 7, "ties": 0} and by["B"] == {"wins": 7, "losses": 3, "ties": 0}
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.teams.delete_many({"league_id": str(lid)})
        security_db.matchups.delete_many({"league_id": str(lid)})
        security_db.audit_log.delete_many({"league_id": str(lid)})


def test_standings_points_default_to_2_1_0_and_can_be_changed():
    from services.standings_rank import standings_points, standings_points_rule, valid_standings_points
    team = {"category_wins": 10, "category_ties": 3, "category_losses": 7, "wins": 4, "ties": 1, "losses": 2}
    each = {"scoring_format": "h2h-each"}
    assert standings_points_rule(each) == {"win": 2, "tie": 1, "loss": 0}
    assert standings_points(team, each) == 23                                   # category record: 10*2 + 3
    assert standings_points(team, {"scoring_format": "h2h-categories"}) == 9
    assert standings_points(team, {**each, "standings_points": {"win": 3, "tie": 1}}) == 33    # loss stays 0
    assert valid_standings_points({"win": 3, "tie": 1, "loss": 0}) and valid_standings_points({"win": 2.5})
    assert not valid_standings_points({"win": -1}) and not valid_standings_points({"draw": 1}) and not valid_standings_points({"win": True})


def test_category_leagues_rank_on_standings_points():
    teams = [{"_id": "a", "category_wins": 10, "category_ties": 0, "category_losses": 10},       # 20
             {"_id": "b", "category_wins": 9, "category_ties": 4, "category_losses": 7}]         # 22
    each = {"scoring_format": "h2h-each"}
    assert [t["_id"] for t in rank_teams(teams, None, each)] == ["b", "a"]                      # ties count
    assert [t["_id"] for t in rank_teams(teams, None, {**each, "standings_points": {"tie": 0}})] == ["a", "b"]


def test_games_back_follows_the_record_the_league_ranks_on():
    from services.standings_rank import games_back
    first = {"wins": 3, "losses": 1, "category_wins": 24, "category_ties": 2, "category_losses": 14}     # 50 points
    second = {"wins": 2, "losses": 2, "category_wins": 21, "category_ties": 2, "category_losses": 17}    # 44 points
    each = {"scoring_format": "h2h-each"}                                                                # category record
    assert games_back(first, first, each) == 0
    assert games_back(first, second, each) == 3.0                       # 6 points back, 2 per win
    assert games_back(first, second, {**each, "standings_points": {"win": 3}}) == 3.0     # 74 vs 65: 9 back, 3 per win
    # one win per matchup: games back from the matchup record, as in a points league
    assert games_back(first, second, {"scoring_format": "h2h-categories"}) == 1.0
    assert games_back(first, second, {"scoring_format": "h2h-points"}) == 1.0
    assert games_back(None, second) == 0.0


def test_playoff_winner_is_the_one_the_format_decided_not_the_points():
    from routes.leagues import _settled_winner
    # Home took more categories but scored fewer fantasy points: home advances in a category league.
    cat = {"home_team_id": "h", "away_team_id": "a", "home_score": 300, "away_score": 340, "winner": "h",
           "home_categories_won": 5, "away_categories_won": 4}
    assert _settled_winner(cat) == "h"
    tie = {**cat, "winner": None, "home_categories_won": 4, "away_categories_won": 4}
    assert _settled_winner(tie) is None                                            # needs the commissioner's mark
    pts = {"home_team_id": "h", "away_team_id": "a", "home_score": 300, "away_score": 340}
    assert _settled_winner(pts) == "a"                                             # points leagues unchanged


def test_settings_changes_are_kept_30_days_for_site_admins_only(security_db, security_users):
    import os
    import requests
    from bson import ObjectId
    owner = security_users()
    lid = ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t256h", "commissioner_id": owner["id"], "season": "2026-27",
                                    "scoring_format": "h2h-categories", "current_teams": 0, "max_teams": 4})
    base = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api"
    try:
        assert requests.put(f"{base}/leagues/{lid}", json={"scoring_format": "h2h-each"}, headers=owner["headers"]).status_code == 200
        row = security_db.league_settings_history.find_one({"league_id": str(lid)})
        assert row["changes"]["scoring_format"] == {"from": "h2h-categories", "to": "h2h-each"}
        assert 29 <= (row["expires_at"] - row["changed_at"]).days <= 30
        assert requests.get(f"{base}/admin/leagues/{lid}/settings-history", headers=owner["headers"]).status_code == 403
        admin = requests.Session()
        assert admin.post(f"{base}/auth/login", json={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]}).ok
        got = admin.get(f"{base}/admin/leagues/{lid}/settings-history")
        assert got.status_code == 200 and got.json()["retention_days"] == 30
        assert got.json()["changes"][0]["changes"]["scoring_format"]["from"] == "h2h-categories"
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.league_settings_history.delete_many({"league_id": str(lid)})
        security_db.audit_log.delete_many({"league_id": str(lid)})


def test_a_tied_playoff_matchup_goes_to_the_team_the_leagues_tiebreakers_rank_higher():
    from services.standings_rank import break_tie
    league = {"scoring_format": "h2h-each", "standings_tiebreakers": ["category_wins", "points_for"]}
    a = {"_id": "a", "category_wins": 20, "category_ties": 0, "category_losses": 10, "points_for": 100}
    b = {"_id": "b", "category_wins": 20, "category_ties": 0, "category_losses": 10, "points_for": 90}
    h2h = {"a": {"x": {"cat_wins": 30}}, "b": {"x": {"cat_wins": 41}}}
    assert break_tie(a, b, h2h, league) == "b"                                   # category_wins decides (41 vs 30)
    assert break_tie(b, a, h2h, league) == "b"                                   # whichever side is home
    league["standings_tiebreakers"] = ["points_for"]
    assert break_tie(a, b, h2h, league) == "a"                                   # the manager's order decides
    level = {**b, "points_for": 100}
    assert break_tie(a, level, {}, {"scoring_format": "h2h-each", "standings_tiebreakers": ["points_for"]}) is None
    better = {**b, "category_wins": 25}
    assert break_tie(a, better, {}, league) == "b"                               # standings points come first


def test_playoff_tiebreakers_follow_the_leagues_own_order():
    from services.standings_rank import break_tie, playoff_options_for, playoff_tiebreaker_order, valid_tiebreakers
    each = {"scoring_format": "h2h-each"}
    assert playoff_tiebreaker_order(each) == ["higher_seed"]                                  # default: higher seed
    assert playoff_tiebreaker_order({**each, "playoff_tiebreakers": ["points_for"]}) == ["points_for"]
    assert playoff_tiebreaker_order({**each, "playoff_tiebreakers": ["division_wins"]}) == ["higher_seed"]   # wrong format
    assert "higher_seed" in playoff_options_for({"scoring_format": "h2h-points"}) and "division_wins" in playoff_options_for({"scoring_format": "h2h-points"})
    assert valid_tiebreakers(["higher_seed", "category_wins"], playoff_options_for(each))

    a = {"_id": "a", "category_wins": 20, "category_ties": 0, "category_losses": 10, "points_for": 100}     # better record
    b = {"_id": "b", "category_wins": 15, "category_ties": 0, "category_losses": 15, "points_for": 500}     # scored more
    assert break_tie(a, b, {}, each) == "a"                                                  # higher seed (default)
    assert break_tie(b, a, {}, {**each, "playoff_tiebreakers": ["points_for"]}) == "b"        # most points instead
    assert break_tie(a, b, {}, {**each, "playoff_tiebreakers": ["points_for", "higher_seed"]}) == "b"   # first rule wins
    level = {**a, "points_for": 500}
    assert break_tie(level, {**b, "points_for": 500}, {}, {**each, "playoff_tiebreakers": ["points_for", "higher_seed"]}) == "a"   # falls through
    assert break_tie(a, {**a, "_id": "c"}, {}, each) is None                                  # nothing separates them
    assert break_tie(a, b, {}, {**each, "playoff_tiebreakers": []}) is None                   # no rules on: commissioner marks


def test_points_league_playoff_ties_use_the_playoff_tiebreakers_too():
    from services.standings_rank import break_tie
    league = {"scoring_format": "h2h-points", "playoff_tiebreakers": ["head_to_head_wins", "higher_seed"]}
    a = {"_id": "a", "wins": 9, "losses": 3, "points_for": 900}
    b = {"_id": "b", "wins": 7, "losses": 5, "points_for": 1000}
    assert break_tie(a, b, {"a": {"b": {"wins": 0}}, "b": {"a": {"wins": 2}}}, league) == "b"   # b won the season series
    assert break_tie(a, b, {}, league) == "a"                                                    # series level: higher seed


def test_playoff_tiebreakers_are_validated_against_the_leagues_format(security_db, security_users):
    import os
    import requests
    from bson import ObjectId
    owner = security_users()
    lid = ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t256p", "commissioner_id": owner["id"], "season": "2026-27",
                                    "scoring_format": "h2h-each", "current_teams": 0, "max_teams": 4})
    url = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api/leagues/{lid}"
    try:
        ok = requests.put(url, json={"playoff_tiebreakers": ["category_wins", "higher_seed"]}, headers=owner["headers"])
        assert ok.status_code == 200 and security_db.leagues.find_one({"_id": lid})["playoff_tiebreakers"] == ["category_wins", "higher_seed"]
        assert requests.put(url, json={"playoff_tiebreakers": ["division_wins"]}, headers=owner["headers"]).status_code == 400   # points rule
        assert requests.put(url, json={"playoff_tiebreakers": ["points_for", "points_for"]}, headers=owner["headers"]).status_code == 422
        assert requests.put(url, json={"playoff_tiebreakers": []}, headers=owner["headers"]).status_code == 200
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.league_settings_history.delete_many({"league_id": str(lid)})
        security_db.audit_log.delete_many({"league_id": str(lid)})


def test_a_site_admin_can_restore_a_settings_change_in_one_click(security_db, security_users):
    import os
    import requests
    from bson import ObjectId
    owner = security_users()
    lid = ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t256r", "commissioner_id": owner["id"], "season": "2026-27",
                                    "scoring_format": "h2h-categories", "current_teams": 0, "max_teams": 4})
    base = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api"
    try:
        assert requests.put(f"{base}/leagues/{lid}", json={"scoring_format": "h2h-each"}, headers=owner["headers"]).status_code == 200
        assert requests.put(f"{base}/leagues/{lid}", json={"standings_points": {"win": 3, "tie": 1, "loss": 0}}, headers=owner["headers"]).status_code == 200
        entries = {next(iter(r["changes"])): str(r["_id"]) for r in security_db.league_settings_history.find({"league_id": str(lid)})}
        restore = lambda s, key: s.post(f"{base}/admin/leagues/{lid}/settings-history/{entries[key]}/restore")
        assert requests.post(f"{base}/admin/leagues/{lid}/settings-history/{entries['scoring_format']}/restore", headers=owner["headers"]).status_code == 403
        admin = requests.Session()
        assert admin.post(f"{base}/auth/login", json={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]}).ok
        found = admin.get(f"{base}/admin/leagues/search", params={"q": "t256r"}).json()["leagues"]
        assert [x["id"] for x in found] == [str(lid)]
        # a field is restored: it had no value before, so it is removed again
        out = restore(admin, "standings_points")
        assert out.status_code == 200 and out.json()["restored"] == ["standings_points"], out.text
        assert "standings_points" not in security_db.leagues.find_one({"_id": lid})
        assert restore(admin, "standings_points").status_code == 409                       # only once
        # a change that was changed again afterwards is not overwritten
        assert requests.put(f"{base}/leagues/{lid}", json={"scoring_format": "h2h-categories"}, headers=owner["headers"]).status_code == 200
        out = restore(admin, "scoring_format")
        assert out.status_code == 409
        assert security_db.leagues.find_one({"_id": lid})["scoring_format"] == "h2h-categories"
        # the restore is kept in the history, so it can be undone too
        hist = admin.get(f"{base}/admin/leagues/{lid}/settings-history").json()["changes"]
        assert any(h["restores"] == entries["standings_points"] and h["role"] == "site_admin" for h in hist)
        assert next(h for h in hist if h["id"] == entries["standings_points"])["restored_at"]
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.league_settings_history.delete_many({"league_id": str(lid)})
        security_db.audit_log.delete_many({"league_id": str(lid)})


def test_a_league_can_be_taken_back_across_several_format_changes(security_db, security_users):
    import os
    import time
    import requests
    from bson import ObjectId
    owner = security_users()
    lid = ObjectId()
    security_db.leagues.insert_one({"_id": lid, "name": "t256m", "commissioner_id": owner["id"], "season": "2026-27",
                                    "scoring_format": "h2h-categories", "current_teams": 0, "max_teams": 4})
    base = f"{os.environ.get('BASE_URL', os.environ.get('REACT_APP_BACKEND_URL', 'http://web')).rstrip('/')}/api"
    put = lambda body: requests.put(f"{base}/leagues/{lid}", json=body, headers=owner["headers"]).status_code
    try:
        for body in ({"scoring_format": "h2h-each"}, {"standings_points": {"win": 3, "tie": 1, "loss": 0}},
                     {"scoring_format": "h2h-points"}, {"scoring_format": "h2h-categories"}):
            assert put(body) == 200
            time.sleep(0.02)
        first = str(security_db.league_settings_history.find_one({"league_id": str(lid), "changes.scoring_format.from": "h2h-categories",
                                                                  "changes.scoring_format.to": "h2h-each"})["_id"])
        admin = requests.Session()
        assert admin.post(f"{base}/auth/login", json={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]}).ok
        # undoing only the first change is not possible: the format was changed again since
        assert admin.post(f"{base}/admin/leagues/{lid}/settings-history/{first}/restore").status_code == 409
        # going back to before it undoes all four changes, newest first
        out = admin.post(f"{base}/admin/leagues/{lid}/settings-history/{first}/restore", params={"through": "true"})
        assert out.status_code == 200, out.text
        assert out.json()["versions"] == 4 and out.json()["restored"] == ["standings_points"], out.json()
        doc = security_db.leagues.find_one({"_id": lid})
        assert doc["scoring_format"] == "h2h-categories" and "standings_points" not in doc
        # a middle version works too: back to the format before the points league
        assert put({"scoring_format": "h2h-points"}) == 200
        time.sleep(0.02)
        assert put({"scoring_format": "h2h-each"}) == 200
        mid = str(security_db.league_settings_history.find_one({"league_id": str(lid), "changes.scoring_format.to": "h2h-points",
                                                                "restores": {"$exists": False}}, sort=[("changed_at", -1)])["_id"])
        assert admin.post(f"{base}/admin/leagues/{lid}/settings-history/{mid}/restore", params={"through": "true"}).status_code == 200
        assert security_db.leagues.find_one({"_id": lid})["scoring_format"] == "h2h-categories"
    finally:
        security_db.leagues.delete_one({"_id": lid})
        security_db.league_settings_history.delete_many({"league_id": str(lid)})
        security_db.audit_log.delete_many({"league_id": str(lid)})
