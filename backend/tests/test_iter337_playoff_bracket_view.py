"""The playoff bracket page's data: projected from standings until matchups exist, then built from the real matchups."""
import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


class Bracket:
    def __init__(self, fixture, db, users):
        self.db, self.league_id, self.owner = db, fixture["league_id"], fixture["owner"]
        self.stranger = users()
        db.teams.delete_many({"league_id": self.league_id})
        db.leagues.update_one({"_id": ObjectId(self.league_id)}, {"$unset": {"playoff_teams": "", "playoffs_enabled": ""}})

    def teams(self, count):
        """`count` teams where team 1 is best: wins fall as the number rises."""
        self.ids = [str(self.db.teams.insert_one({"league_id": self.league_id, "name": f"Team {i}", "owner_id": self.owner["id"], "wins": 20 - i,
                                                  "losses": i, "ties": 0, "points_for": 1000 - i, "roster": []}).inserted_id)
                    for i in range(1, count + 1)]
        return self.ids

    def league(self, **fields):
        self.db.leagues.update_one({"_id": ObjectId(self.league_id)}, {"$set": fields})

    def get(self, who=None):
        return requests.get(f"{API_URL}/api/leagues/{self.league_id}/playoff-bracket", headers=(who or self.owner)["headers"], timeout=20)

    def matchup(self, rnd, home, away, **fields):
        return self.db.matchups.insert_one({"league_id": self.league_id, "is_playoff": True, "bracket_round": rnd, "week": 20 + rnd, "status": "scheduled",
                                            "home_team_id": home, "away_team_id": away, **fields}).inserted_id


@pytest.fixture
def bracket(private_team, security_db, security_users):
    world = Bracket(private_team, security_db, security_users)
    try:
        yield world
    finally:
        security_db.matchups.delete_many({"league_id": world.league_id})


def test_only_members_see_the_bracket(bracket):
    bracket.teams(4)
    assert requests.get(f"{API_URL}/api/leagues/{bracket.league_id}/playoff-bracket", timeout=10).status_code == 401
    assert bracket.get(bracket.stranger).status_code == 403


def test_a_league_without_playoffs_or_with_too_few_teams_has_no_bracket(bracket):
    bracket.teams(1)
    assert bracket.get().json() == {"rounds": [], "playoff_teams": [], "bye_teams": [], "status": "insufficient_teams"}
    bracket.league(playoffs_enabled=False)
    assert bracket.get().json()["status"] == "disabled"


@pytest.mark.parametrize("teams, size, round_names, byes", [
    (2, 2, ["Championship"], 0),
    (4, 4, ["Semifinals", "Championship"], 0),
    (5, 4, ["Semifinals", "Championship"], 0),
    (6, 4, ["Semifinals", "Championship"], 0),
    (8, 6, ["Quarterfinals", "Semifinals", "Championship"], 2),
    (10, 6, ["Quarterfinals", "Semifinals", "Championship"], 2),
])
def test_before_playoff_matchups_exist_the_bracket_is_projected_from_standings(bracket, teams, size, round_names, byes):
    ids = bracket.teams(teams)
    body = bracket.get().json()
    assert body["status"] == "projected" and body["playoff_size"] == size
    assert [r["name"] for r in body["rounds"]] == round_names
    assert [t["team_id"] for t in body["playoff_teams"]] == ids[:size], "seeded by record"
    assert len(body["bye_teams"]) == byes
    first = body["rounds"][0]["matchups"][0]
    if size != 6:
        assert first["high_seed"]["seed"] == 1 and first["low_seed"]["seed"] == size
        assert first["projected_winner"] == ids[0], "the higher seed is projected to win"


def test_a_commissioner_set_size_of_eight_gives_a_full_three_round_bracket(bracket):
    ids = bracket.teams(10)
    bracket.league(playoff_teams=8)
    body = bracket.get().json()
    assert [r["name"] for r in body["rounds"]] == ["Quarterfinals", "Semifinals", "Championship"]
    quarters = [(m["high_seed"]["seed"], m["low_seed"]["seed"]) for m in body["rounds"][0]["matchups"]]
    assert quarters == [(1, 8), (4, 5), (2, 7), (3, 6)]


def test_a_single_stored_round_is_shown_as_the_championship(bracket):
    ids = bracket.teams(4)
    bracket.matchup(1, ids[0], ids[3], status="completed", home_score=10, away_score=12, winner=ids[3], week=21)
    body = bracket.get().json()
    assert body["status"] == "actual"
    assert [r["name"] for r in body["rounds"]] == ["Championship"]
    only = body["rounds"][0]["matchups"][0]
    assert (only["home_score"], only["away_score"], only["week"]) == (10, 12, 21)
    assert only["projected_winner"] == ids[3], "the settled result, not the higher seed"


def test_with_playoff_matchups_the_bracket_is_built_from_them_with_labels_for_open_slots(bracket):
    ids = bracket.teams(4)
    bracket.league(playoff_rounds=2, playoff_seeding_method="high_vs_low", consolation_enabled=True)
    done = bracket.matchup(1, ids[0], ids[3], status="completed", home_score=10, away_score=4, winner=ids[0], decided_by_tiebreaker=True)
    bracket.matchup(1, ids[1], ids[2])
    body = bracket.get().json()
    assert body["status"] == "actual" and body["seeding_method"] == "high_vs_low" and body["consolation_enabled"] is True
    semis, final = body["rounds"]
    assert (semis["name"], final["name"]) == ("Semifinals", "Championship")
    assert semis["matchups"][0]["matchup_id"] == str(done) and semis["matchups"][0]["decided_by_tiebreaker"] is True
    assert semis["matchups"][0]["projected_winner"] == ids[0] and semis["matchups"][0]["status"] == "completed"
    assert semis["matchups"][1]["status"] == "actual" and semis["matchups"][1]["projected_winner"] == ids[1], "a game to come projects the higher seed"
    # The final has no teams yet: each open slot names where its team comes from.
    open_final = final["matchups"][0]
    assert open_final["is_synthetic"] is True and open_final["high_seed"] is None
    assert open_final["high_seed_label"] == "Winner: Team 1"
    assert open_final["low_seed_label"].startswith("Winner of ")


def test_a_finished_final_names_the_champion_and_a_six_team_bracket_lists_the_byes(bracket):
    ids = bracket.teams(8)
    bracket.league(playoff_teams=6, playoff_rounds=3)
    bracket.matchup(1, ids[2], ids[5])
    bracket.matchup(1, ids[3], ids[4])
    bracket.matchup(2, ids[0], None)
    bracket.matchup(3, ids[0], ids[1], status="completed", home_score=9, away_score=3, winner=ids[0])
    body = bracket.get().json()
    assert [t["team_id"] for t in body["bye_teams"]] == [ids[0], ids[1]]
    assert [t["team_id"] for t in body["rounds"][0]["byes"]] == [ids[0], ids[1]]
    assert [r["name"] for r in body["rounds"]] == ["Quarterfinals", "Semifinals", "Championship"]
    assert body["champion"]["decided"] is True and body["champion"]["champion"]["team_id"] == ids[0]
