"""Closing a week: who wins, how winners move through a playoff bracket, and what a final crowns."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


class League:
    """A commissioner's league whose teams' scores come from the goals on their rosters."""

    def __init__(self, fixture, db):
        self.fixture, self.db = fixture, db
        self.id, self.owner = fixture["league_id"], fixture["owner"]
        self.player_ids = []
        db.leagues.update_one({"_id": ObjectId(self.id)}, {"$unset": {"season_start_date": ""}, "$set": {"scoring_format": "head_to_head"}})
        db.teams.delete_many({"league_id": self.id})

    def team(self, name, goals):
        player = self.db.players.insert_one({"name": f"Close {name} {uuid.uuid4().hex[:5]}", "position": "C", "goals": goals, "assists": 0}).inserted_id
        self.player_ids.append(player)
        return str(self.db.teams.insert_one({"league_id": self.id, "name": name, "owner_id": self.owner["id"], "roster": [str(player)],
                                             "wins": 0, "losses": 0, "ties": 0, "points_for": 0, "points_against": 0}).inserted_id)

    def matchup(self, week, home, away, **fields):
        names = {str(t["_id"]): t["name"] for t in self.db.teams.find({"league_id": self.id})}
        doc = {"league_id": self.id, "week": week, "status": "scheduled", "home_team_id": home, "away_team_id": away,
               "home_team_name": names.get(home, "TBD"), "away_team_name": names.get(away, "TBD"), "home_score": 0, "away_score": 0, **fields}
        return str(self.db.matchups.insert_one(doc).inserted_id)

    def close(self, week, headers=None):
        return requests.post(f"{API_URL}/api/matchups/simulate-week", headers=self.owner["headers"] if headers is None else headers,
                             json={"league_id": self.id, "week": week}, timeout=60)

    def get(self, collection, _id):
        return self.db[collection].find_one({"_id": ObjectId(_id)})


@pytest.fixture
def league(private_team, security_db):
    world = League(private_team, security_db)
    try:
        yield world
    finally:
        for collection in ("matchups", "activity_feed", "audit_log", "week_summaries", "tbd_deadline_pings", "team_rewards", "draft_picks",
                           "notifications", "trades"):
            security_db[collection].delete_many({"league_id": world.id})
        security_db.players.delete_many({"_id": {"$in": world.player_ids}})


# ---------------------------------------------------------------- who may close a week

def test_only_the_commissioner_closes_a_week_with_matchups_to_score(league, security_users):
    a, b = league.team("A", 5), league.team("B", 1)
    assert league.close(1, headers={}).status_code == 401
    assert league.close(1, headers=security_users()["headers"]).status_code == 403, "a stranger"
    assert league.close(1).status_code == 400, "no matchups scheduled for the week"
    league.matchup(1, a, "")
    assert league.close(1).status_code == 400, "an open schedule slot has to be filled first"


def test_the_higher_scoring_team_wins_ties_are_ties_and_records_follow(league):
    a, b, c, d = league.team("A", 5), league.team("B", 1), league.team("C", 3), league.team("D", 3)
    first, tied = league.matchup(1, a, b), league.matchup(1, c, d)
    body = league.close(1).json()
    rows = {(r["home"], r["away"]): r for r in body["results"] if "home" in r}
    assert rows[("A", "B")]["winner"] == "A" and rows[("C", "D")]["winner"] == "Tie"
    assert league.get("matchups", first)["status"] == "completed" and league.get("matchups", first)["winner"] == a
    assert league.get("matchups", tied)["winner"] is None
    assert (league.get("teams", a)["wins"], league.get("teams", b)["losses"], league.get("teams", c)["ties"]) == (1, 1, 1)
    summaries = {s["team_name"]: s for s in league.db.week_summaries.find({"league_id": league.id})}
    assert summaries["A"]["win"] is True and summaries["B"]["loss"] is True and summaries["C"]["tie"] is True


def test_a_closed_week_cannot_be_closed_again(league):
    league.matchup(1, league.team("A", 5), league.team("B", 1))
    assert league.close(1).status_code == 200
    assert league.close(1).status_code == 400


# ---------------------------------------------------------------- other league formats

def test_all_play_gives_every_team_a_record_against_the_whole_league(league):
    a, b, c = league.team("A", 5), league.team("B", 3), league.team("C", 1)
    league.db.leagues.update_one({"_id": ObjectId(league.id)}, {"$set": {"scoring_format": "all_play"}})
    league.matchup(1, a, b)
    assert league.close(1).status_code == 200
    # Head-to-head wins are counted on top of the all-play record: A beat B, then beat both teams again.
    assert (league.get("teams", a)["wins"], league.get("teams", a)["losses"]) == (3, 0)
    assert (league.get("teams", c)["wins"], league.get("teams", c)["losses"]) == (0, 2)


def test_guillotine_eliminates_the_lowest_scoring_team(league):
    a, b, c = league.team("A", 5), league.team("B", 3), league.team("C", 1)
    league.db.leagues.update_one({"_id": ObjectId(league.id)}, {"$set": {"scoring_format": "guillotine"}})
    league.matchup(1, a, b)
    body = league.close(1).json()
    assert {"eliminated": "C", "score": body["results"][-1]["score"]} == body["results"][-1]
    assert league.get("teams", c)["eliminated"] is True and not league.get("teams", a).get("eliminated")


# ---------------------------------------------------------------- playoff brackets

def _semi_finals(league):
    a, b, c, d = league.team("A", 9), league.team("B", 1), league.team("C", 7), league.team("D", 2)
    semis = [league.matchup(1, a, b, is_playoff=True, bracket_round=1), league.matchup(1, c, d, is_playoff=True, bracket_round=1)]
    final = league.matchup(2, None, None, is_playoff=True, bracket_round=2, is_final=True, bracket="championship",
                           home_team_tbd=True, away_team_tbd=True)
    return (a, b, c, d), semis, final


def test_winners_move_into_the_next_round_and_the_league_is_told_once(league):
    (a, b, c, d), semis, final = _semi_finals(league)
    assert league.close(1).status_code == 200
    next_round = league.get("matchups", final)
    assert (next_round["home_team_id"], next_round["home_team_name"]) == (a, "A")
    assert (next_round["away_team_id"], next_round["away_team_name"]) == (c, "C")
    notes = list(league.db.notifications.find({"league_id": league.id, "type": "playoff_bracket_advance"}))
    assert {n["message"] for n in notes} == {"A defeats B", "C defeats D"}
    assert all(n["title"] == "Round 1 advanced" for n in notes)
    assert league.db.tbd_deadline_pings.count_documents({"league_id": league.id, "bracket": "playoff_advance"}) == 2


def test_a_tied_playoff_game_goes_to_the_better_regular_season_team(league):
    a, b = league.team("A", 4), league.team("B", 4)
    league.db.teams.update_one({"_id": ObjectId(a)}, {"$set": {"wins": 8, "losses": 2}})
    league.db.teams.update_one({"_id": ObjectId(b)}, {"$set": {"wins": 3, "losses": 7}})
    for i in range(3):    # regular-season results the standings are read from
        league.db.matchups.insert_one({"league_id": league.id, "week": 90 + i, "status": "completed", "home_team_id": a, "away_team_id": b,
                                       "home_team_name": "A", "away_team_name": "B", "home_score": 10, "away_score": 5, "winner": a})
    playoff = league.matchup(1, a, b, is_playoff=True, bracket_round=1)
    league.matchup(2, None, None, is_playoff=True, bracket_round=2)
    assert league.close(1).status_code == 200
    done = league.get("matchups", playoff)
    assert done["winner"] == a and done["decided_by_tiebreaker"] is True


@pytest.mark.parametrize("bracket, team_field, activity", [
    ("conference", "conference_winner_at", "conference_awarded"),
    ("division_final", "division_winner_at", "division_awarded"),
])
def test_winning_a_conference_or_division_final_marks_the_team_and_logs_it(league, bracket, team_field, activity):
    a, b = league.team("A", 5), league.team("B", 1)
    league.matchup(1, a, b, is_playoff=True, is_final=True, bracket=bracket)
    assert league.close(1).status_code == 200
    assert league.get("teams", a).get(team_field) and not league.get("teams", b).get(team_field)
    assert league.db.activity_feed.find_one({"league_id": league.id, "event_type": activity})
    assert league.db.audit_log.find_one({"league_id": league.id, "action": activity})["diff"]["winner_team_id"] == a


def test_the_championship_final_crowns_the_champion_and_marks_the_runner_up(league):
    a, b = league.team("A", 5), league.team("B", 1)
    # An accepted trade with no conditions left to meet is waiting on this moment; one that cannot run must not stop the crowning.
    league.db.trades.insert_one({"league_id": league.id, "conditional": True, "status": "accepted", "conditions": [],
                                 "proposer_team_id": a, "target_team_id": b, "assets_offered": [], "assets_requested": []})
    league.db.trades.insert_one({"league_id": league.id, "status": "executed", "pick_upgrades": [{"x": 1}]})
    league.matchup(1, a, b, is_playoff=True, is_final=True, bracket="championship")
    assert league.close(1).status_code == 200
    assert league.get("teams", a)["championship_won_at"] and league.get("teams", b)["playoff_runner_up_at"]
    feed = league.db.activity_feed.find_one({"league_id": league.id, "event_type": "championship_awarded"})
    assert "A won the championship" in feed["description"]
    assert league.db.audit_log.find_one({"league_id": league.id, "action": "championship_awarded"})["diff"]["runner_up_team_id"] == b


def test_the_consolation_final_awards_the_prize_the_commissioner_set(league):
    a, b = league.team("A", 5), league.team("B", 1)
    prize = {"type": "compensation_pick", "fallback_pick_round": 2, "fallback_pick_year": 2030}
    league.db.leagues.update_one({"_id": ObjectId(league.id)}, {"$set": {"consolation_prize": prize}})
    league.matchup(1, a, b, is_consolation=True, is_playoff=True, is_final=True, bracket="consolation")
    assert league.close(1).status_code == 200
    assert league.get("teams", a)["consolation_won_at"]
    reward = league.db.team_rewards.find_one({"league_id": league.id})
    assert reward["team_id"] == a and reward["status"] == "pending_commissioner_fulfillment"
    pick = league.db.draft_picks.find_one({"league_id": league.id, "current_team_id": a})
    assert pick["year"] == 2030 and pick["round"] == 2 and pick["pick_type"] == "compensation"
    assert league.db.activity_feed.find_one({"league_id": league.id, "event_type": "consolation_awarded"})["description"].endswith(
        "Awarded compensation R2 pick in 2030")


def test_a_consolation_final_without_a_prize_just_records_the_win(league):
    a, b = league.team("A", 5), league.team("B", 1)
    league.matchup(1, a, b, is_consolation=True, is_playoff=True, is_final=True, bracket="consolation")
    assert league.close(1).status_code == 200
    assert league.get("teams", a)["consolation_won_at"] and league.db.team_rewards.count_documents({"league_id": league.id}) == 0
