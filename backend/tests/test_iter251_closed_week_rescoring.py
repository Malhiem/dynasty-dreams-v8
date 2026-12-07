"""A closed week is not final: NHL corrections and commissioner adjustments
re-score it, and a flipped result brings records, ELO and the bracket with it.
The week's scoring itself is scripted; nothing reaches the NHL."""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from security_http_fixtures import security_db, security_users  # noqa: F401
from services import matchup_rescore
from services.matchup_rescore import rescore_for_corrections, rescore_matchup, rescore_week


def run(fn):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    return asyncio.run(go())


class World:
    """One league, two teams and one closed matchup that the home team won 100-90."""

    def __init__(self, db, *, playoff=False, week=3, categories=False):
        self.db = db
        self.lid = ObjectId()
        self.home, self.away = ObjectId(), ObjectId()
        self.mid = ObjectId()
        self.league = {"_id": self.lid, "name": "t251", "commissioner_id": "c1", "season": "2026-27",
                       "season_start_date": "2026-11-09", "matchup_length_days": 7}
        if categories:
            self.league.update({"scoring_format": "h2h-categories", "roto_categories": ["goals", "hits", "wins"]})
        db.leagues.insert_one(self.league)
        for tid, name, rating, rec in ((self.home, "Home", 1500.0, {"wins": 5, "losses": 2}),
                                       (self.away, "Away", 1500.0, {"wins": 2, "losses": 5})):
            db.teams.insert_one({"_id": tid, "league_id": str(self.lid), "name": name, "owner_id": f"o-{name}",
                                 "co_owner_ids": [], "rating": rating, "points_for": 700.0, "points_against": 650.0,
                                 **({"wins": 5, "losses": 2, "ties": 1} if categories else rec)})
        self.m = {"_id": self.mid, "league_id": str(self.lid), "week": week, "status": "completed",
                  "home_team_id": str(self.home), "away_team_id": str(self.away),
                  "home_team_name": "Home", "away_team_name": "Away",
                  "home_score": 100.0, "away_score": 90.0, "winner": None if categories else str(self.home), "is_playoff": playoff}
        db.matchups.insert_one(self.m)
        for tid, name, win in ((self.home, "Home", True), (self.away, "Away", False)):
            db.week_summaries.insert_one({"league_id": str(self.lid), "season": "2026-27", "week": week, "team_id": str(tid),
                                          "points_for": 100.0 if win else 90.0, "points_against": 90.0 if win else 100.0,
                                          "win": win, "loss": not win, "tie": False})

    def team(self, tid):
        return self.db.teams.find_one({"_id": tid})

    def cleanup(self):
        self.db.leagues.delete_one({"_id": self.lid})
        self.db.teams.delete_many({"league_id": str(self.lid)})
        self.db.matchups.delete_many({"league_id": str(self.lid)})
        self.db.week_summaries.delete_many({"league_id": str(self.lid)})
        self.db.audit_log.delete_many({"league_id": str(self.lid)})


@pytest.fixture
def world(security_db):
    w = World(security_db)
    yield w
    w.cleanup()


@pytest.fixture
def scores(monkeypatch):
    """Script what each team scores this time round: scores[team_id] = points."""
    table = {}

    async def fake(db, league, config, team_id, week, fallback=None):
        return table[str(team_id)]
    monkeypatch.setattr(matchup_rescore, "week_team_score", fake)
    return table


def rescore(w, **kw):
    m = w.db.matchups.find_one({"_id": w.mid})
    return run(lambda db: rescore_matchup(db, w.league, m, config={}, **kw))


def test_a_win_that_becomes_a_loss_updates_everything(world, scores):
    told = []

    async def notify(uid, kind, title, body, league_id, link):
        told.append((uid, kind, body))
    scores.update({str(world.home): 88.0, str(world.away): 95.5})          # the NHL moved points to Away's players
    out = rescore(world, notify=notify)
    assert out["changed"] and out["result_changed"]
    m = world.db.matchups.find_one({"_id": world.mid})
    assert (m["home_score"], m["away_score"], m["winner"]) == (88.0, 95.5, str(world.away))
    assert m["rescore_count"] == 1 and m["rescore_reason"] == "nhl_correction"
    h, a = world.team(world.home), world.team(world.away)
    assert (h["wins"], h["losses"], h["points_for"], h["points_against"]) == (4, 3, 688.0, 655.5)
    assert (a["wins"], a["losses"], a["points_for"], a["points_against"]) == (3, 4, 705.5, 638.0)
    ws = world.db.week_summaries.find_one({"team_id": str(world.home), "league_id": str(world.lid)})
    assert (ws["points_for"], ws["win"], ws["loss"]) == (88.0, False, True)
    assert world.db.audit_log.count_documents({"league_id": str(world.lid), "action": "matchup_rescored"}) == 1
    assert sorted(t[0] for t in told) == ["o-Away", "o-Home"] and any("is now a win" in t[2] for t in told) and any("is now a loss" in t[2] for t in told)


def test_a_loss_that_becomes_a_tie_and_back(world, scores):
    scores.update({str(world.home): 90.0, str(world.away): 90.0})
    assert rescore(world)["result_changed"]
    h = world.team(world.home)
    assert (h["wins"], h["ties"], h["losses"]) == (4, 1, 2) and h["points_for"] == 690.0
    m = world.db.matchups.find_one({"_id": world.mid})
    assert m["winner"] is None
    scores.update({str(world.home): 80.0, str(world.away): 90.0})
    assert rescore(world)["result_changed"]
    h, a = world.team(world.home), world.team(world.away)
    assert (h["wins"], h["ties"], h["losses"]) == (4, 0, 3) and (a["wins"], a["ties"], a["losses"]) == (3, 0, 4)


def test_a_score_change_that_keeps_the_result_moves_points_only(world, scores):
    scores.update({str(world.home): 101.5, str(world.away): 90.0})
    out = rescore(world)
    assert out["changed"] and not out["result_changed"]
    h = world.team(world.home)
    assert (h["wins"], h["losses"], h["points_for"]) == (5, 2, 701.5)


def test_nothing_changes_when_the_numbers_do_not(world, scores):
    scores.update({str(world.home): 100.0, str(world.away): 90.0})
    assert rescore(world) == {"changed": False}
    assert world.team(world.home)["wins"] == 5 and "rescore_count" not in world.db.matchups.find_one({"_id": world.mid})


def test_commissioner_adjustments_are_added_and_kept_through_later_corrections(world, scores):
    world.db.matchups.update_one({"_id": world.mid}, {"$set": {"score_adjustments": {"home": 0, "away": 12.0}}})
    scores.update({str(world.home): 100.0, str(world.away): 90.0})
    out = rescore(world, actor="c1", reason="adjustment: goal credited by league ruling")
    assert out["result_changed"]
    m = world.db.matchups.find_one({"_id": world.mid})
    assert (m["away_score"], m["winner"]) == (102.0, str(world.away)) and m["rescored_by"] == "c1"
    scores[str(world.home)] = 105.0                                   # a later NHL correction
    rescore(world)
    m = world.db.matchups.find_one({"_id": world.mid})
    assert (m["home_score"], m["away_score"], m["winner"]) == (105.0, 102.0, str(world.home))


def test_elo_is_redone_from_the_ratings_before_the_game(world, scores):
    from routes.ratings import update_pair
    new_h, new_a, delta = update_pair(1500.0, 1500.0, 1.0)             # the original close: Home won
    for tid, other, rating, d, score, res in ((world.home, world.away, new_h, delta, 1.0, "W"), (world.away, world.home, new_a, -delta, 0.0, "L")):
        world.db.teams.update_one({"_id": tid}, {"$set": {"rating": rating, "rating_history": [{
            "matchup_id": str(world.mid), "rating_before": 1500.0, "rating_after": rating, "delta": d, "score": score, "result": res}]}})
    world.db.matchups.update_one({"_id": world.mid}, {"$set": {"elo_applied": True, "elo_home_delta": delta, "elo_away_delta": -delta}})
    scores.update({str(world.home): 80.0, str(world.away): 95.0})
    assert rescore(world)["result_changed"]
    h, a = world.team(world.home), world.team(world.away)
    assert round(h["rating"], 1) == 1484.0 and round(a["rating"], 1) == 1516.0      # K=32: +/-16 instead of -/+16
    assert round(h["rating"] + a["rating"], 6) == 3000.0                              # still zero-sum
    assert h["rating_history"][0]["result"] == "L" and a["rating_history"][0]["result"] == "W"


def test_a_hand_marked_result_is_left_alone(world, scores):
    world.db.matchups.update_one({"_id": world.mid}, {"$set": {"marked_by": "c1"}})
    scores.update({str(world.home): 1.0, str(world.away): 99.0})
    assert rescore(world)["skipped"] == "result was set by hand"
    assert world.team(world.home)["wins"] == 5


def test_a_playoff_flip_moves_the_winner_into_the_next_round(security_db, scores):
    w = World(security_db, playoff=True)
    try:
        sibling, nxt, other = ObjectId(), ObjectId(), ObjectId()
        security_db.matchups.update_one({"_id": w.mid}, {"$set": {"bracket_round": 1}})
        security_db.matchups.insert_one({"_id": sibling, "league_id": str(w.lid), "is_playoff": True, "bracket_round": 1, "status": "scheduled"})
        security_db.matchups.insert_one({"_id": nxt, "league_id": str(w.lid), "is_playoff": True, "bracket_round": 2, "status": "scheduled",
                                         "home_team_id": str(w.home), "home_team_name": "Home", "away_team_id": None})
        scores.update({str(w.home): 70.0, str(w.away): 95.0})
        assert rescore(w)["result_changed"]
        t = security_db.matchups.find_one({"_id": nxt})
        assert t["home_team_id"] == str(w.away) and t["home_team_name"] == "Away"
        # once the next round has been played, the earlier result is locked
        security_db.matchups.update_one({"_id": nxt}, {"$set": {"status": "completed"}})
        scores.update({str(w.home): 99.0, str(w.away): 10.0})
        out = rescore(w)
        assert not out["changed"] and "already been played" in out["blocked"]
        assert security_db.matchups.find_one({"_id": w.mid})["winner"] == str(w.away)
    finally:
        w.cleanup()


def test_a_final_cannot_be_flipped_after_the_crown(security_db, scores):
    w = World(security_db, playoff=True)
    try:
        security_db.matchups.update_one({"_id": w.mid}, {"$set": {"is_final": True, "bracket_round": 3}})
        scores.update({str(w.home): 50.0, str(w.away): 99.0})
        out = rescore(w)
        assert not out["changed"] and "crowned" in out["blocked"]
        assert w.team(w.home)["wins"] == 5
        scores.update({str(w.home): 103.0, str(w.away): 99.0})            # same winner, new score: allowed
        assert rescore(w)["changed"]
    finally:
        w.cleanup()


def test_only_weeks_that_cover_a_corrected_date_are_rescored(world, scores):
    scores.update({str(world.home): 88.0, str(world.away): 95.5})
    # week 3 of this league is 2026-11-23 .. 2026-11-29
    assert run(lambda db: rescore_for_corrections(db, {"2026-12-05"})) ["matchups_changed"] == 0
    assert world.db.matchups.find_one({"_id": world.mid})["winner"] == str(world.home)
    out = run(lambda db: rescore_for_corrections(db, {"2026-11-25"}))
    assert out["results_changed"] >= 1 and world.db.matchups.find_one({"_id": world.mid})["winner"] == str(world.away)
    assert run(lambda db: rescore_for_corrections(db, set())) == {"leagues": 0, "matchups_changed": 0, "results_changed": 0, "blocked": 0}


def test_rescore_week_covers_every_closed_matchup_of_the_week(world, scores):
    scores.update({str(world.home): 88.0, str(world.away): 95.5})
    res = run(lambda db: rescore_week(db, world.league, 3))
    assert len(res) == 1 and res[0]["result_changed"]


def test_score_routes_exist_for_commissioners_only():
    src = open(os.path.join(os.path.dirname(__file__), "..", "routes", "matchup_rescore.py")).read()
    assert src.count('detail="Only the commissioner can change scores"') == 1
    assert "/matchups/rescore-week" in src and "/matchups/{matchup_id}/score-adjustment" in src
    assert "Only a closed week can be adjusted" in src and "Category leagues" in src


# ── the endpoints, over HTTP ─────────────────────────────────────────────────
import requests


def _base():
    return os.environ.get("BASE_URL", os.environ.get("REACT_APP_BACKEND_URL", "http://web")).rstrip("/")


def test_only_the_commissioner_can_rescore_or_adjust_over_http(security_db, security_users, scores):
    owner, stranger = security_users(), security_users()
    w = World(security_db)
    try:
        security_db.leagues.update_one({"_id": w.lid}, {"$set": {"commissioner_id": owner["id"]}})
        scores.update({str(w.home): 88.0, str(w.away): 95.5})
        url = f"{_base()}/api"
        body = {"home_adjustment": 5, "away_adjustment": 0, "reason": "league ruling"}
        assert requests.post(f"{url}/matchups/rescore-week", json={"league_id": str(w.lid), "week": 3}).status_code in (401, 403)
        r = requests.post(f"{url}/matchups/rescore-week", json={"league_id": str(w.lid), "week": 3}, headers=stranger["headers"])
        assert r.status_code == 403
        r = requests.post(f"{url}/matchups/{w.mid}/score-adjustment", json=body, headers=stranger["headers"])
        assert r.status_code == 403
        r = requests.post(f"{url}/matchups/{w.mid}/score-adjustment", json={**body, "reason": "x"}, headers=owner["headers"])
        assert r.status_code == 422                                        # a reason is required
        r = requests.post(f"{url}/matchups/{ObjectId()}/score-adjustment", json=body, headers=owner["headers"])
        assert r.status_code == 404
        security_db.matchups.update_one({"_id": w.mid}, {"$set": {"status": "scheduled"}})
        r = requests.post(f"{url}/matchups/{w.mid}/score-adjustment", json=body, headers=owner["headers"])
        assert r.status_code == 400 and "close the week first" in r.json()["detail"]
    finally:
        w.cleanup()


# ── category leagues: stat adjustments and assigned category wins ────────────
@pytest.fixture
def cat_world(security_db, monkeypatch):
    w = World(security_db, categories=True)
    stats = {str(w.home): {"goals": 10, "hits": 50, "wins": 2}, str(w.away): {"goals": 8, "hits": 60, "wins": 2}}

    async def fake_stats(db, team_id, league_id, start, end, categories):
        return dict(stats[str(team_id)])
    monkeypatch.setattr("services.h2h_scoring.allocate_team_period_roto_stats", fake_stats)

    async def fake_pts(db, league, config, team_id, week, fallback=None):
        return 100.0 if str(team_id) == str(w.home) else 90.0
    monkeypatch.setattr(matchup_rescore, "week_team_score", fake_pts)
    w.stats = stats
    yield w
    w.cleanup()


def test_category_scoring_is_recomputed_from_the_stats(cat_world):
    w = cat_world
    out = rescore(w)                                   # 1 category each, one tied: a tie, as stored
    assert out["changed"] and not out["result_changed"]
    m = w.db.matchups.find_one({"_id": w.mid})
    assert (m["home_categories_won"], m["away_categories_won"], m["winner"]) == (1, 1, None)
    assert rescore(w) == {"changed": False}            # nothing new: nothing written
    assert w.db.matchups.find_one({"_id": w.mid})["rescore_count"] == 1
    w.stats[str(w.away)]["hits"] = 40                  # an NHL correction takes hits off Away
    out = rescore(w)
    assert out["result_changed"] and w.db.matchups.find_one({"_id": w.mid})["winner"] == str(w.home)
    h = w.team(w.home)
    assert (h["wins"], h["ties"]) == (6, 0)


def test_stat_adjustments_inflate_or_deflate_a_category(cat_world):
    w = cat_world
    w.db.matchups.update_one({"_id": w.mid}, {"$set": {"category_adjustments": {
        "stats": {"home": {}, "away": {"hits": -20}}, "winners": {}}}})
    assert rescore(w, actor="c1", reason="adjustment: penalty")["result_changed"]
    m = w.db.matchups.find_one({"_id": w.mid})
    hits = next(r for r in m["category_results"] if r["category"] == "hits")
    assert (hits["away"], hits["winner"], hits.get("adjusted")) == (40, str(w.home), True)
    assert m["winner"] == str(w.home) and (m["home_categories_won"], m["away_categories_won"]) == (2, 0)


def test_a_category_can_be_awarded_while_the_stats_stay_as_they_were(cat_world):
    w = cat_world
    w.db.matchups.update_one({"_id": w.mid}, {"$set": {"category_adjustments": {"stats": {}, "winners": {"wins": "away"}}}})
    assert rescore(w)["result_changed"]
    m = w.db.matchups.find_one({"_id": w.mid})
    wins = next(r for r in m["category_results"] if r["category"] == "wins")
    assert (wins["home"], wins["away"], wins["winner"], wins["overridden"]) == (2, 2, str(w.away), True)   # equal stats, Away takes it
    assert m["winner"] == str(w.away)
    w.stats[str(w.home)]["wins"] = 9                   # a later correction does not undo the ruling
    rescore(w)
    assert w.db.matchups.find_one({"_id": w.mid})["winner"] == str(w.away)
    a = w.team(w.away)
    assert (a["wins"], a["ties"]) == (6, 0)


def test_category_adjustment_requests_are_checked_over_http(security_db, security_users, monkeypatch):
    owner = security_users()
    cat, pts = World(security_db, categories=True), World(security_db)
    try:
        for w in (cat, pts):
            security_db.leagues.update_one({"_id": w.lid}, {"$set": {"commissioner_id": owner["id"]}})
        url = f"{_base()}/api/matchups"
        post = lambda w, body: requests.post(f"{url}/{w.mid}/score-adjustment", json={"reason": "league ruling", **body}, headers=owner["headers"])
        assert "by category" in post(cat, {"home_adjustment": 5}).json()["detail"]
        assert "Not a category" in post(cat, {"category_stat_adjustments": {"home": {"assists": 1}}}).json()["detail"]
        assert "Not a category" in post(cat, {"category_winners": {"saves": "home"}}).json()["detail"]
        assert post(cat, {"category_winners": {"goals": "nobody"}}).status_code == 422
        assert "only apply to category leagues" in post(pts, {"category_winners": {"goals": "home"}}).json()["detail"]
    finally:
        cat.cleanup()
        pts.cleanup()


# ── what members see ─────────────────────────────────────────────────────────
from services.matchup_rescore import attach_intervention, intervention_summary


def test_members_see_that_a_matchup_was_changed_and_why_but_not_who_by_id():
    untouched = {"_id": "a", "status": "completed"}
    assert intervention_summary(untouched) is None and "intervention" not in attach_intervention([dict(untouched)])[0]
    m = {"_id": "b", "rescore_count": 2, "rescored_at": "2026-12-04T10:00:00+00:00", "rescored_by": "user-77",
         "adjustment_log": [{"by": "user-77", "at": "t1", "reason": "penalty for an illegal lineup", "home": 0, "away": -5.0}],
         "score_adjustments": {"home": 0, "away": -5.0},
         "category_results": [{"category": "hits", "adjusted": True}, {"category": "wins", "overridden": True}, {"category": "goals"}]}
    out = attach_intervention([m])[0]
    info = out["intervention"]
    assert info["rescored"] and info["adjusted"] and info["rescored_by_commissioner"]
    assert info["adjusted_categories"] == ["hits"] and info["overridden_categories"] == ["wins"]
    assert info["history"] == [{"at": "t1", "reason": "penalty for an illegal lineup", "by": "Commissioner",
                                "home": 0, "away": -5.0, "category_adjustments": None}]
    assert "adjustment_log" not in out and "rescored_by" not in out and "user-77" not in str(info)
    nhl_only = {"_id": "c", "rescore_count": 1, "rescored_by": "system"}
    info = intervention_summary(nhl_only)
    assert info["rescored"] and not info["adjusted"] and not info["rescored_by_commissioner"] and info["history"] == []


def test_the_matchup_endpoints_carry_the_summary_over_http(security_db, security_users):
    owner = security_users()
    w = World(security_db)
    try:
        security_db.leagues.update_one({"_id": w.lid}, {"$set": {"commissioner_id": owner["id"]}})
        security_db.teams.update_one({"_id": w.home}, {"$set": {"owner_id": owner["id"]}})
        security_db.matchups.update_one({"_id": w.mid}, {"$set": {
            "rescore_count": 1, "rescored_by": owner["id"],
            "adjustment_log": [{"by": owner["id"], "at": "t", "reason": "league ruling", "home": 3.0, "away": 0}],
            "score_adjustments": {"home": 3.0, "away": 0}}})
        r = requests.get(f"{_base()}/api/matchups/{w.lid}/results", params={"week": 3}, headers=owner["headers"])
        assert r.status_code == 200, r.text
        m = r.json()[0]
        assert m["intervention"]["history"][0]["reason"] == "league ruling" and owner["id"] not in str(m["intervention"])
        assert "adjustment_log" not in m
    finally:
        w.cleanup()


def test_category_record_is_rebuilt_from_the_matchup_after_every_rescore(cat_world):
    w = cat_world
    rescore(w)                                          # 1 each, 1 tied
    h, a = w.team(w.home), w.team(w.away)
    assert (h["category_wins"], h["category_losses"], h["category_ties"]) == (1, 1, 1)
    assert (a["category_wins"], a["category_losses"], a["category_ties"]) == (1, 1, 1)
    w.stats[str(w.away)]["hits"] = 40                   # correction: Home now takes hits too
    rescore(w)
    h, a = w.team(w.home), w.team(w.away)
    assert (h["category_wins"], h["category_losses"], h["category_ties"]) == (2, 0, 1)
    assert (a["category_wins"], a["category_losses"], a["category_ties"]) == (0, 2, 1)
    rescore(w)                                          # nothing new: counters are not added to again
    assert w.team(w.home)["category_wins"] == 2


def test_each_category_leagues_are_scored_on_categories_too(cat_world):
    w = cat_world
    w.db.leagues.update_one({"_id": w.lid}, {"$set": {"scoring_format": "h2h-each"}})
    assert rescore(w)["changed"]
    assert w.db.matchups.find_one({"_id": w.mid})["home_categories_won"] == 1


def test_a_tied_category_playoff_matchup_is_settled_by_the_leagues_tiebreakers(cat_world):
    w = cat_world
    # Regular season: week 1, Away scored more in a game both teams drew level on categories.
    other = w.db.matchups.insert_one({"league_id": str(w.lid), "week": 1, "status": "completed", "is_playoff": False,
                                      "home_team_id": str(w.home), "away_team_id": str(w.away),
                                      "home_score": 200.0, "away_score": 100.0, "winner": None,
                                      "home_categories_won": 2, "away_categories_won": 2, "categories_tied": 1,
                                      "category_results": [{"winner": str(w.home)}] * 2 + [{"winner": str(w.away)}] * 2 + [{"winner": None}]}).inserted_id
    w.league["standings_tiebreakers"] = ["points_for"]
    w.db.matchups.update_one({"_id": w.mid}, {"$set": {"is_playoff": True, "bracket_round": 1, "week": 9}})
    rescore(w)                                              # one category each and one tied: level
    m = w.db.matchups.find_one({"_id": w.mid})
    assert m["winner"] == str(w.home) and m["decided_by_tiebreaker"] is True        # Home scored more in the regular season
    w.db.matchups.update_one({"_id": other}, {"$set": {"home_score": 100.0, "away_score": 300.0}})
    rescore(w)                                              # the regular season now favours Away
    m = w.db.matchups.find_one({"_id": w.mid})
    assert m["winner"] == str(w.away) and m["decided_by_tiebreaker"] is True
    w.stats[str(w.away)]["hits"] = 40                       # a correction gives Home the categories outright
    rescore(w)
    m = w.db.matchups.find_one({"_id": w.mid})
    assert m["winner"] == str(w.home) and m["decided_by_tiebreaker"] is False
