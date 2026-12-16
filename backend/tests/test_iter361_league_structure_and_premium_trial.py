"""League structure saves (divisions and conferences, with the lock), the playoff bracket overlay of real matchups, and the premium trial countdown."""
from datetime import datetime, timedelta, timezone

import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from test_iter337_playoff_bracket_view import Bracket, bracket  # noqa: F401


def put_divisions(league_id, user, assignments, lock=None):
    body = {"assignments": assignments}
    if lock is not None:
        body["lock"] = lock
    return requests.put(f"{API_URL}/api/leagues/{league_id}/divisions", json=body, headers=user["headers"], timeout=20)


def assignment(team_id, division, conference):
    return {"team_id": team_id, "division": division, "conference": conference}


def make_teams(db, league_id, owner_id, count):
    db.teams.delete_many({"league_id": league_id})
    return [str(db.teams.insert_one({"league_id": league_id, "name": f"T{i}", "owner_id": owner_id, "roster": []}).inserted_id) for i in range(count)]


def test_a_structure_save_needs_a_commissioner_and_a_real_league(private_team, security_db, security_users):
    stranger = security_users()
    league_id = private_team["league_id"]
    team = make_teams(security_db, league_id, private_team["owner"]["id"], 1)[0]
    assert put_divisions(league_id, stranger, [assignment(team, "A", "East")]).status_code == 403
    assert put_divisions(str(ObjectId()), private_team["owner"], []).status_code == 404


def test_the_lock_pins_each_division_to_its_conference_and_a_later_save_cannot_move_it(private_team, security_db):
    league_id, owner = private_team["league_id"], private_team["owner"]
    a, b, c, d = make_teams(security_db, league_id, owner["id"], 4)
    unlocked = put_divisions(league_id, owner, [assignment(a, "Atlantic", "East"), assignment(b, "Atlantic", "West"), assignment(c, "Central", "West"), assignment(d, "Central", "West")])
    assert unlocked.status_code == 200, "an unlocked save may be inconsistent while the commissioner is still moving teams"
    clash = put_divisions(league_id, owner, [assignment(a, "Atlantic", "East"), assignment(b, "Atlantic", "West"), assignment(c, "Central", "West"), assignment(d, "Central", "West")], lock=True)
    assert clash.status_code == 409
    detail = clash.json()["detail"]
    assert detail["code"] == "division_conference_mapping_conflict" and detail["structure_locked"] is False
    assert {c["reason"] for c in detail["conflicts"]} == {"same_division_different_conference"} and detail["conflicts"][0]["expected_conference"] == "East"
    ok = put_divisions(league_id, owner, [assignment(b, "Atlantic", "East"), assignment(c, "Central", "West")], lock=True)
    assert ok.status_code == 200, ok.text
    league = security_db.leagues.find_one({"_id": ObjectId(league_id)})
    assert league["structure_locked"] is True and league["division_conference_map"] == {"Atlantic": "East", "Central": "West"}
    assert league["audit_log"][-1]["lock_activated"] is True
    moved = put_divisions(league_id, owner, [assignment(c, "Central", "East"), assignment(d, "Central", "East")])
    assert moved.status_code == 409
    locked = moved.json()["detail"]
    assert locked["structure_locked"] is True and locked["locked_map"] == {"Atlantic": "East", "Central": "West"}
    assert {c["team_id"] for c in locked["conflicts"] if c["reason"] == "locked_mapping_violation"} == {c_ for c_ in (c, d)}
    only_one = put_divisions(league_id, owner, [assignment(c, "Central", "East")])
    assert only_one.status_code == 409 and {x["reason"] for x in only_one.json()["detail"]["conflicts"]} == {"same_division_different_conference", "locked_mapping_violation"}
    assert put_divisions(league_id, owner, [assignment(a, "Atlantic", "East")]).status_code == 200, "a save that respects the lock still goes through"


def test_every_team_must_keep_both_a_division_and_a_conference(private_team, security_db):
    league_id, owner = private_team["league_id"], private_team["owner"]
    a, b = make_teams(security_db, league_id, owner["id"], 2)
    refused = put_divisions(league_id, owner, [assignment(a, "Atlantic", None)])
    assert refused.status_code == 400
    missing = refused.json()["detail"]["missing"]
    assert {m["team_id"] for m in missing} == {a, b}, "the team that was not mentioned has none either"


def test_real_playoff_matchups_overlay_the_projected_bracket_with_scores_and_the_winner(bracket):
    one, two, three, four = bracket.teams(4)
    bracket.matchup(0, one, four, status="completed", home_score=61.5, away_score=48.0, week=21)
    bracket.matchup(0, two, three, status="in_progress", home_score=12.0, away_score=15.0, week=21)
    body = bracket.get().json()
    first_round = body["rounds"][0]["matchups"]
    done = next(m for m in first_round if m["high_seed"]["team_id"] == one)
    live = next(m for m in first_round if m["high_seed"]["team_id"] == two)
    assert done["status"] == "completed" and done["home_score"] == 61.5 and done["away_score"] == 48.0 and done["projected_winner"] == one
    assert live["status"] == "in_progress" and live["away_score"] == 15.0 and done["decided_by_tiebreaker"] is False
    assert live["projected_winner"] == two, "an unfinished game keeps the seed projection"


def test_the_premium_trial_counts_down_from_the_day_a_paid_feature_was_switched_on(private_team, security_db, security_users):
    league_id, owner = private_team["league_id"], private_team["owner"]
    league = {"_id": ObjectId(league_id)}

    def status(who=owner):
        return requests.get(f"{API_URL}/api/leagues/{league_id}/premium-status", headers=who["headers"], timeout=20)
    assert status(security_users()).status_code == 403
    security_db.leagues.update_one(league, {"$set": {"premium": False, "salary_cap_enabled": False, "minors_enabled": False}, "$unset": {"premium_trial_started_at": ""}})
    assert status().json() == {"paid": False, "trial_started_at": None, "trial_expires_at": None, "trial_seconds_left": None, "trial_expired": False, "enabled_features": []}
    security_db.leagues.update_one(league, {"$set": {"salary_cap_enabled": True, "minors_enabled": True}})
    assert status().json()["enabled_features"] == ["salary_cap", "minors"] and status().json()["trial_expires_at"] is None, "no clock until the trial has started"
    security_db.leagues.update_one(league, {"$set": {"premium_trial_started_at": (datetime.now(timezone.utc) - timedelta(days=13)).isoformat()}})
    running = status().json()
    assert running["trial_expired"] is False and 0 < running["trial_seconds_left"] <= 86400
    security_db.leagues.update_one(league, {"$set": {"premium_trial_started_at": datetime.now(timezone.utc) - timedelta(days=20)}})
    over = status().json()
    assert over["trial_expired"] is True and over["trial_seconds_left"] == 0
    security_db.leagues.update_one(league, {"$set": {"premium_trial_started_at": "not a date"}})
    assert status().json()["trial_started_at"] is None
    security_db.leagues.update_one(league, {"$set": {"premium": True}})
    assert status().json()["paid"] is True and status().json()["trial_expired"] is False
