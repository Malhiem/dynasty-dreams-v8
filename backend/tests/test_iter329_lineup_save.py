"""Saving a team's lineup: who may, section limits, league lineup rules, the lineup lock and emergency changes."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

LOCKED = {"roster_lock_type": "daily", "lineup_lock_minutes_before": 1440}   # frozen all day, whatever the date


class Lineups:
    def __init__(self, fixture, db, users):
        self.db, self.league_id, self.commissioner = db, fixture["league_id"], fixture["owner"]
        self.team_id = fixture["id"]
        self.manager = users()
        self.manager_team = str(db.teams.insert_one({"league_id": self.league_id, "name": "Manager team", "owner_id": self.manager["id"],
                                                     "roster": [], "lineup": {}}).inserted_id)
        self.players = []

    def player(self, **fields):
        pid = self.db.players.insert_one({"name": f"Lineup {uuid.uuid4().hex[:6]}", "position": "C", **fields}).inserted_id
        self.players.append(pid)
        return str(pid)

    def league(self, **fields):
        self.db.leagues.update_one({"_id": ObjectId(self.league_id)}, {"$set": fields})

    def save(self, lineup, as_manager=True, team_id=None, headers=None):
        who = self.manager if as_manager else self.commissioner
        return requests.post(f"{API_URL}/api/teams/{team_id or (self.manager_team if as_manager else self.team_id)}/lineup",
                             headers=who["headers"] if headers is None else headers, json={"lineup": lineup}, timeout=20)

    def team(self, team_id=None):
        return self.db.teams.find_one({"_id": ObjectId(team_id or self.manager_team)})


@pytest.fixture
def lineups(private_team, security_db, security_users):
    world = Lineups(private_team, security_db, security_users)
    try:
        yield world
    finally:
        for collection in ("activity_feed", "player_lineup_periods", "lineup_audit", "lineup_events"):
            security_db[collection].delete_many({"league_id": world.league_id})
        security_db.players.delete_many({"_id": {"$in": world.players}})


def _starter(pid, section="forward", slot="C"):
    return {pid: {"section": section, "slot": slot}}


def test_only_the_owner_or_a_commissioner_can_save_a_lineup(lineups, security_users):
    pid = lineups.player()
    assert lineups.save(_starter(pid), headers={}).status_code == 401
    assert lineups.save(_starter(pid), team_id=str(ObjectId())).status_code == 404
    stranger = security_users()
    assert lineups.save(_starter(pid), headers=stranger["headers"]).status_code == 403
    assert lineups.save(_starter(pid), as_manager=False, team_id=lineups.manager_team).status_code == 200, "the commissioner may edit any team"


def test_a_saved_lineup_is_cleaned_counted_and_logged(lineups):
    a, b, c, d = (lineups.player() for _ in range(4))
    body = lineups.save({a: {"section": "forward", "slot": "C"}, b: {"section": "DEFENSE"}, c: {"section": "nonsense"}, d: "oops"}).json()
    assert body["saved"] is True and body["lineup_size"] == 3 and body["starter_count"] == 2 and body["warnings"] == []
    saved = lineups.team()["lineup"]
    assert saved[a] == {"section": "forward", "slot": "C"} and saved[b] == {"section": "defense", "slot": "DEF"}
    assert saved[c]["section"] == "bench" and d not in saved, "an unknown section becomes bench; a malformed entry is dropped"
    feed = lineups.db.activity_feed.find_one({"league_id": lineups.league_id, "event_type": "lineup_change"})
    assert feed["message"].startswith("Manager team updated lineup:") and feed["metadata"]["move_count"] == 3


def test_saving_the_same_lineup_again_logs_nothing_new(lineups):
    a = lineups.player()
    lineups.save(_starter(a))
    before = lineups.db.activity_feed.count_documents({"league_id": lineups.league_id, "event_type": "lineup_change"})
    assert lineups.save(_starter(a)).status_code == 200
    assert lineups.db.activity_feed.count_documents({"league_id": lineups.league_id, "event_type": "lineup_change"}) == before


def test_each_reserve_section_has_a_size_limit_and_a_disabled_section_takes_nobody(lineups):
    a, b, c = (lineups.player() for _ in range(3))
    lineups.league(bench_spots=1, ir_slots=1, ir_plus_slots=0, taxi_squad_size=0, minors_spots=0)
    over = lineups.save({a: {"section": "bench"}, b: {"section": "bench"}})
    assert over.status_code == 400 and "Bench has 2 players but the league only allows 1" in over.json()["detail"]
    over = lineups.save({a: {"section": "ir"}, b: {"section": "ir"}})
    assert over.status_code == 400 and "IR has 2 players" in over.json()["detail"]
    for section, label in (("ir-plus", "IR+"), ("taxi", "Taxi Squad"), ("minors", "Minors Pool")):
        refused = lineups.save({c: {"section": section}})
        assert refused.status_code == 400 and f"{label} is disabled for this league" in refused.json()["detail"], section
    assert lineups.save({a: {"section": "bench"}, b: {"section": "ir"}}).status_code == 200


def test_too_few_starters_is_refused_where_illegal_rosters_are_banned_and_a_warning_elsewhere(lineups):
    a = lineups.player()
    lineups.league(min_active_players=3, allow_illegal_rosters=False)
    refused = lineups.save(_starter(a))
    assert refused.status_code == 400 and "requires at least 3" in refused.json()["detail"]
    lineups.league(allow_illegal_rosters=True)
    allowed = lineups.save(_starter(a)).json()
    assert [w["code"] for w in allowed["warnings"]] == ["min_active_players"]


def test_starters_under_the_games_played_minimum_come_back_as_warnings(lineups):
    veteran, rookie = lineups.player(games_played=40), lineups.player(stats={"games_played": 3}, name="Rookie Rick")
    lineups.league(min_games_played=10)
    body = lineups.save({**_starter(veteran), **_starter(rookie, "defense", "D"), "not-an-object-id": {"section": "forward"}}).json()
    assert [(w["code"], w["player_name"], w["games_played"], w["required"]) for w in body["warnings"]] == [("min_games_played", "Rookie Rick", 3, 10)]


def test_a_frozen_lineup_is_refused_to_owners_but_not_to_commissioners(lineups):
    a = lineups.player()
    lineups.league(**LOCKED)
    refused = lineups.save(_starter(a))
    assert refused.status_code == 400 and "Daily lock active" in refused.json()["detail"]
    assert lineups.save(_starter(a), as_manager=False, team_id=lineups.manager_team).status_code == 200


def test_the_playoff_lock_settings_replace_the_regular_ones_in_the_playoffs(lineups):
    a = lineups.player()
    lineups.league(roster_lock_type="daily", lineup_lock_minutes_before=0, playoff_roster_lock_override=True, playoff_start_week=10,
                   playoff_end_week=12, current_week=11, playoff_roster_lock_type="daily", playoff_lineup_lock_minutes_before=1440)
    assert lineups.save(_starter(a)).status_code == 400
    lineups.league(current_week=5)
    assert lineups.save(_starter(a)).status_code == 200, "regular-season settings apply outside the playoff weeks"


def test_an_emergency_change_gets_through_a_lock_until_the_budget_is_used(lineups):
    a, b = lineups.player(), lineups.player()
    lineups.save({**_starter(a), **_starter(b)})
    lineups.league(**LOCKED, emergency_changes_enabled=True, emergency_changes_regular=1, emergency_changes_scope="season",
                   emergency_eligibility=["any"])
    assert lineups.save(_starter(a)).status_code == 200
    assert lineups.team()["emergency_swaps_used_season"] == 1
    again = lineups.save({**_starter(a), **_starter(b)})
    assert again.status_code == 400 and "Daily lock active" in again.json()["detail"], "the one change is spent"


def test_in_the_playoffs_emergency_changes_use_the_playoff_budget_per_week(lineups):
    a = lineups.player()
    lineups.league(**LOCKED, emergency_changes_enabled=True, emergency_changes_regular=0, emergency_changes_playoffs=2,
                   playoff_start_week=10, playoff_end_week=12, current_week=11, emergency_changes_scope="per_week")
    assert lineups.save(_starter(a)).status_code == 200
    assert lineups.team()["emergency_swaps_used_11"] == 1


def test_emergency_changes_may_be_limited_to_replacing_players_who_cannot_play(lineups):
    healthy, hurt = lineups.player(status="active"), lineups.player(status="injured")
    lineups.save({**_starter(healthy), **_starter(hurt)})
    lineups.league(**LOCKED, emergency_changes_enabled=True, emergency_changes_regular=3, emergency_changes_scope="season",
                   emergency_eligibility=["injured", "suspended"])
    refused = lineups.save(_starter(hurt))
    assert refused.status_code == 400 and "Emergency swap denied" in refused.json()["detail"] and "injured, suspended" in refused.json()["detail"]
    assert lineups.team().get("emergency_swaps_used_season") in (None, 0), "a refused swap costs nothing"
    assert lineups.save(_starter(healthy)).status_code == 200, "dropping the injured player is allowed"
    assert lineups.team()["emergency_swaps_used_season"] == 1
