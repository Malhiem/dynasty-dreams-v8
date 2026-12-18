"""Adding a free agent to a roster: IR-compliance lock, position limits, commissioner overrides and minors auto-placement."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


class Roster:
    def __init__(self, fixture, db, users):
        self.db, self.league_id = db, fixture["league_id"]
        self.owner = fixture["owner"]                                  # also the league's commissioner
        self.manager = users()
        db.leagues.update_one({"_id": ObjectId(self.league_id)}, {"$set": {"roster_spots": 20, "season": "2026-2027"}})
        self.team_id = str(db.teams.insert_one({"league_id": self.league_id, "name": "Add team", "owner_id": self.manager["id"], "roster": [],
                                                "lineup": {}}).inserted_id)
        self.players = []

    def player(self, name="Free", **fields):
        pid = self.db.players.insert_one({"name": f"{name} {uuid.uuid4().hex[:5]}", "position": "C", "salary": 1_000_000, **fields}).inserted_id
        self.players.append(pid)
        return str(pid)

    def league(self, **fields):
        self.db.leagues.update_one({"_id": ObjectId(self.league_id)}, {"$set": fields})

    def team(self, **fields):
        self.db.teams.update_one({"_id": ObjectId(self.team_id)}, {"$set": fields})

    def doc(self):
        return self.db.teams.find_one({"_id": ObjectId(self.team_id)})

    def add(self, player_id, who=None, **body):
        return requests.post(f"{API_URL}/api/roster/{self.team_id}/add", headers=(who or self.manager)["headers"],
                             json={"player_id": player_id, **body}, timeout=20)


@pytest.fixture
def roster(private_team, security_db, security_users):
    world = Roster(private_team, security_db, security_users)
    try:
        yield world
    finally:
        for collection in ("activity_feed", "notifications", "player_ownership_periods"):
            security_db[collection].delete_many({"league_id": world.league_id})
        security_db.players.delete_many({"_id": {"$in": world.players}})


def test_a_free_agent_is_added_logged_and_counted_against_the_roster(roster):
    p = roster.player("Winger")
    response = roster.add(p)
    assert response.status_code == 200 and response.json()["message"].startswith("Added Winger")
    assert roster.doc()["roster"] == [p]
    assert roster.db.activity_feed.find_one({"league_id": roster.league_id, "event_type": "roster_add"})["message"].startswith("Add team adds Winger")
    assert roster.add(p).status_code == 400, "already on the roster"


def test_a_full_roster_a_missing_player_and_someone_elses_team_are_refused(roster, security_users):
    p = roster.player()
    roster.league(roster_spots=1)
    roster.team(roster=[roster.player("Filler")])
    full = roster.add(p)
    assert full.status_code == 400 and "Roster full (1/1)" in full.json()["detail"]
    roster.league(roster_spots=20)
    assert roster.add(str(ObjectId())).status_code == 404
    assert roster.add(p, who=security_users()).status_code == 403


def test_a_player_on_another_team_in_the_league_cannot_be_added(roster):
    p = roster.player("Taken")
    roster.db.teams.insert_one({"league_id": roster.league_id, "name": "Rival", "roster": [p]})
    refused = roster.add(p)
    assert refused.status_code == 400 and "is on Rival's roster" in refused.json()["detail"]


def test_a_position_limit_stops_an_owner_but_not_the_commissioner_acting_for_the_team(roster):
    roster.league(enforce_position_maxes=True, position_breakdown={"active": {"G": 1}})
    roster.team(roster=[roster.player("Goalie one", position="G")])
    extra = roster.player("Goalie two", position="G")
    refused = roster.add(extra)
    assert refused.status_code == 400 and "G" in refused.json()["detail"]
    allowed = roster.add(extra, who=roster.owner, as_commissioner=True)
    assert allowed.status_code == 200 and extra in roster.doc()["roster"]


def test_a_commissioner_add_is_marked_in_the_activity_feed_and_the_owner_is_told(roster):
    p = roster.player("Gift")
    assert roster.add(p, who=roster.owner).status_code == 403, "without saying they are acting as commissioner"
    assert roster.add(p, who=roster.owner, as_commissioner=True).status_code == 200
    feed = roster.db.activity_feed.find_one({"league_id": roster.league_id, "event_type": "roster_add"})
    assert feed["metadata"]["commissioner_action"] is True and feed["metadata"]["acted_by"] == roster.owner["id"]
    note = roster.db.notifications.find_one({"user_id": roster.manager["id"], "title": "Commissioner added a player"})
    assert note and "Gift" in note["message"]


def test_an_over_the_cap_add_is_refused(roster):
    roster.league(salary_cap_enabled=True, salary_cap=500_000)
    refused = roster.add(roster.player("Pricey", salary=2_000_000))
    assert refused.status_code == 400 and "over the salary cap" in refused.json()["detail"]


def test_adds_are_locked_while_a_healthy_player_sits_on_ir_when_the_league_says_so(roster):
    fake_ir = roster.player("Healthy on IR", injury_status="healthy")
    really_hurt = roster.player("Hurt on IR", injury_status="out")
    roster.team(roster=[fake_ir, really_hurt], lineup={fake_ir: {"section": "ir"}, really_hurt: {"section": "ir"}, "none": {"section": "bench"}})
    roster.league(injury_reserve_compliance_mode="lock_adds")
    refused = roster.add(roster.player())
    assert refused.status_code == 400 and "Add denied: illegal roster" in refused.json()["detail"] and "Healthy on IR" in refused.json()["detail"] and "is on IR but healthy" in refused.json()["detail"]
    assert "Hurt on IR" not in refused.json()["detail"]
    assert roster.add(roster.player(), who=roster.owner, as_commissioner=True).status_code == 200, "commissioners are not held by it"
    roster.league(injury_reserve_compliance_mode="none")
    assert roster.add(roster.player()).status_code == 200


def test_a_prospect_added_with_room_in_the_minors_goes_straight_into_a_minors_slot(roster):
    roster.league(minors_spots=1)
    prospect = roster.player("Prospect", position="G")
    assert roster.add(prospect).status_code == 200
    assert roster.doc()["lineup"][prospect] == {"section": "minors", "slot": "MIN_G"}
    second = roster.player("Second prospect")
    assert roster.add(second).status_code == 200
    assert second not in roster.doc()["lineup"], "the minors pool is full, so the player is not placed"


def test_the_minors_split_by_skaters_and_goalies_places_each_in_its_own_pool(roster):
    roster.league(minors_spots=2, minors_split_enabled=True, minors_skater_spots=1, minors_goalie_spots=1)
    skater, goalie, skater_two = roster.player("S1"), roster.player("G1", position="G"), roster.player("S2")
    for p in (skater, goalie, skater_two):
        assert roster.add(p).status_code == 200
    lineup = roster.doc()["lineup"]
    assert lineup[skater]["slot"] == "MIN" and lineup[goalie]["slot"] == "MIN_G" and skater_two not in lineup
