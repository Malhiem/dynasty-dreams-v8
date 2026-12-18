"""A commissioner corrects a closed category matchup with stat adjustments or an assigned category winner, not with points."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def adjust(user, matchup, **body):
    return requests.post(f"{API_URL}/api/matchups/{matchup}/score-adjustment", headers=user["headers"], json={"reason": "scorer correction", **body}, timeout=30)


def closed_matchup(db, private_team, *, scoring_format):
    league = private_team["league_id"]
    db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"scoring_format": scoring_format, "roto_categories": ["goals", "hits", "wins"],
                                                              "season": "2026-27", "season_start_date": "2026-11-09", "matchup_length_days": 7}})
    db.teams.delete_many({"league_id": league, "_id": {"$ne": ObjectId(private_team["id"])}})
    away = str(db.teams.insert_one({"league_id": league, "name": "Away", "owner_id": "away-owner", "roster": [], "wins": 0, "losses": 0, "ties": 0}).inserted_id)
    return str(db.matchups.insert_one({"league_id": league, "week": 1, "status": "completed", "home_team_id": private_team["id"], "away_team_id": away,
                                       "home_team_name": "Home", "away_team_name": "Away", "home_score": 0, "away_score": 0, "winner": None}).inserted_id)


def test_a_category_league_is_adjusted_by_category_and_the_request_is_checked_first(private_team, security_users, security_db):
    owner, league = private_team["owner"], private_team["league_id"]
    matchup = closed_matchup(security_db, private_team, scoring_format="h2h-categories")
    try:
        assert adjust(owner, matchup, home_adjustment=5).status_code == 400, "points do not apply to a category league"
        assert "not by points" in adjust(owner, matchup, home_adjustment=5).json()["detail"]
        wrong_side = adjust(owner, matchup, category_stat_adjustments={"left": {"goals": 1}})
        assert wrong_side.status_code == 400 and "'home' and 'away'" in wrong_side.json()["detail"]
        unknown = adjust(owner, matchup, category_stat_adjustments={"home": {"icetime": 1}}, category_winners={"giveaways": "home"})
        assert unknown.status_code == 400 and "giveaways" in unknown.json()["detail"] and "icetime" in unknown.json()["detail"]
        assert adjust(owner, matchup, category_winners={"goals": "sideways"}).status_code == 422
        assert adjust(security_users(), matchup, category_winners={"goals": "home"}).status_code in (403, 404)
        done = adjust(owner, matchup, category_stat_adjustments={"home": {"goals": 3, "hits": 0}, "away": {"hits": 2}}, category_winners={"wins": "away"})
        assert done.status_code == 200, done.text
        stored = security_db.matchups.find_one({"_id": ObjectId(matchup)})
        assert stored["category_adjustments"] == {"stats": {"home": {"goals": 3}, "away": {"hits": 2}}, "winners": {"wins": "away"}}
        assert stored["adjustment_log"][0]["reason"] == "scorer correction" and stored["adjustment_log"][0]["by"] == owner["id"]
        assert any(row.get("category") == "wins" for row in (done.json()["category_results"] or []))
        security_db.matchups.update_one({"_id": ObjectId(matchup)}, {"$set": {"marked_by": owner["id"]}})
        held = adjust(owner, matchup, category_winners={"goals": "home"})
        assert held.status_code == 400 and "mark-winner" in held.json()["detail"]
    finally:
        security_db.matchups.delete_many({"league_id": league})


def test_a_points_league_refuses_category_adjustments_and_an_open_week_cannot_be_adjusted(private_team, security_db):
    owner, league = private_team["owner"], private_team["league_id"]
    matchup = closed_matchup(security_db, private_team, scoring_format="head_to_head")
    try:
        refused = adjust(owner, matchup, category_winners={"goals": "home"})
        assert refused.status_code == 400 and "only apply to category leagues" in refused.json()["detail"]
        security_db.matchups.update_one({"_id": ObjectId(matchup)}, {"$set": {"status": "in_progress"}})
        assert "close the week first" in adjust(owner, matchup, home_adjustment=2).json()["detail"]
        assert adjust(owner, str(ObjectId()), home_adjustment=2).status_code == 404
        assert adjust(owner, "not-an-id", home_adjustment=2).status_code in (400, 404)
        assert requests.post(f"{API_URL}/api/matchups/{matchup}/score-adjustment", json={"reason": "no sign in", "home_adjustment": 1}, timeout=20).status_code in (401, 403)
    finally:
        security_db.matchups.delete_many({"league_id": league})
