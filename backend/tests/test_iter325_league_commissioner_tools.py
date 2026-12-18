"""Commissioner tools on a league: the playoff TBD-slot deadline reminder and applying a new roster shape to every team."""
from datetime import date, timedelta

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _call(method, path, headers=None, **kwargs):
    return getattr(requests, method)(f"{API_URL}/api{path}", headers=headers or {}, timeout=20, **kwargs)


def _week_two_starts_in(days):
    """A season start date that puts the start of week 2 (7-day weeks) `days` days from today."""
    return (date.today() + timedelta(days=days) - timedelta(days=7)).isoformat()


@pytest.fixture
def league(private_team, security_users, security_db):
    co = security_users()
    league_id = private_team["league_id"]
    security_db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"co_commissioners": [co["id"]], "matchup_length_days": 7}})
    try:
        yield {**private_team, "co": co, "db": security_db, "commissioner": private_team["owner"]}
    finally:
        security_db.tbd_deadline_pings.delete_many({"league_id": league_id})
        security_db.notifications.delete_many({"league_id": league_id})


def _set(league, **fields):
    league["db"].leagues.update_one({"_id": ObjectId(league["league_id"])}, {"$set": fields})


def _check(league):
    return _call("post", f"/leagues/{league['league_id']}/playoffs/check-tbd-deadlines", league["commissioner"]["headers"])


def _bracket(week, *slots):
    return [{"week": week, "matchups": [{"home": home, "away": away} for home, away in slots]}]


# ---------------------------------------------------------------- TBD deadline reminders

def test_the_tbd_check_needs_sign_in_and_an_existing_league(league):
    assert _call("post", f"/leagues/{league['league_id']}/playoffs/check-tbd-deadlines").status_code == 401
    assert _call("post", f"/leagues/{ObjectId()}/playoffs/check-tbd-deadlines", league["commissioner"]["headers"]).status_code == 404


def test_a_league_with_no_usable_season_start_fires_nothing(league):
    assert _check(league).json() == {"fired": 0, "reason": "season_start_date not configured"}
    _set(league, season_start_date="next Tuesday")
    assert _check(league).json() == {"fired": 0, "reason": "invalid season_start_date"}


def test_commissioners_are_told_once_when_a_bracket_week_with_open_slots_is_two_days_out(league):
    _set(league, season_start_date=_week_two_starts_in(2), playoff_custom_matchups=_bracket(2, ("team-a", "tbd")))
    first = _check(league).json()
    assert first["fired"] == 2, "the commissioner and the co-commissioner, once each"
    notes = list(league["db"].notifications.find({"league_id": league["league_id"], "type": "playoff_tbd_deadline"}))
    assert {n["user_id"] for n in notes} == {league["commissioner"]["id"], league["co"]["id"]}
    assert "Playoff bracket needs matchup setup" in {n["title"] for n in notes}
    assert all("starts in 2 days" in n["message"] for n in notes)
    assert _check(league).json()["fired"] == 0, "asking again the same day does not repeat the reminder"


def test_the_reminder_says_day_not_days_on_the_last_day_and_covers_the_consolation_bracket(league):
    _set(league, season_start_date=_week_two_starts_in(1), consolation_custom_matchups=_bracket(2, (None, "team-b")))
    assert _check(league).json()["fired"] == 2
    note = league["db"].notifications.find_one({"league_id": league["league_id"], "type": "playoff_tbd_deadline"})
    assert "starts in 1 day " in note["message"] and note["title"] == "Consolation bracket needs matchup setup"


@pytest.mark.parametrize("starts_in, bracket", [
    (5, _bracket(2, ("a", "tbd"))),            # too far away
    (-1, _bracket(2, ("a", "tbd"))),           # already started
    (1, _bracket(2, ("a", "b"))),              # every slot filled
    (1, [{"week": "soon", "matchups": [{"home": "a", "away": "tbd"}]}]),   # unreadable week
    (1, [{"week": 0, "matchups": [{"home": "a", "away": "tbd"}]}]),        # no such week
])
def test_nothing_is_sent_outside_the_window_or_when_there_is_nothing_to_set_up(league, starts_in, bracket):
    _set(league, season_start_date=_week_two_starts_in(starts_in), playoff_custom_matchups=bracket)
    assert _check(league).json()["fired"] == 0


# ---------------------------------------------------------------- applying a roster shape

def test_applying_a_roster_shape_sets_every_teams_limits_and_trims_the_extra_players(league):
    db = league["db"]
    _set(league, roster_spots=2, bench_spots=1, minors_spots=0)
    db.teams.update_one({"_id": ObjectId(league["id"])}, {"$set": {"roster": ["p1", "p2", "p3", "p4", "p5"]}})
    small = str(db.teams.insert_one({"league_id": league["league_id"], "name": "Small", "roster": ["q1"]}).inserted_id)

    response = _call("post", f"/leagues/{league['league_id']}/propagate-roster-shape", league["commissioner"]["headers"])
    assert response.status_code == 200
    assert response.json()["cap"] == 3 and response.json()["shape"] == {"roster_spots": 2, "bench_spots": 1, "minors_spots": 0}
    assert response.json()["teams_trimmed"] == 1 and response.json()["teams_updated"] == db.teams.count_documents({"league_id": league["league_id"]})

    big = db.teams.find_one({"_id": ObjectId(league["id"])})
    assert big["roster"] == ["p1", "p2", "p3"] and (big["roster_max"], big["active_max"], big["bench_max"], big["minors_max"]) == (3, 2, 1, 0)
    assert db.teams.find_one({"_id": ObjectId(small)})["roster"] == ["q1"], "a short roster is left alone"


def test_a_co_commissioner_can_apply_a_roster_shape_but_a_manager_cannot(league, security_users):
    path = f"/leagues/{league['league_id']}/propagate-roster-shape"
    assert _call("post", path, league["co"]["headers"]).status_code == 200
    assert _call("post", path, security_users()["headers"]).status_code == 403
    assert _call("post", path).status_code == 401
    assert _call("post", "/leagues/not-an-id/propagate-roster-shape", league["commissioner"]["headers"]).status_code == 400
    assert _call("post", f"/leagues/{ObjectId()}/propagate-roster-shape", league["commissioner"]["headers"]).status_code == 404
