"""The players page query: availability, team, position, injury and search filters, as a manager in a league sees them."""
import uuid

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


@pytest.fixture
def pool(private_team, security_db):
    """Five players: C and D on our team, RW on another team, LW (injured, watched, on the trade block) and G (on waivers) free."""
    tag = f"TEST_iter324_{uuid.uuid4().hex[:8]}"
    team_code = "Z" + tag[-6:].upper()      # an NHL team code no real player has
    league_id, my_team = private_team["league_id"], private_team["id"]

    def player(suffix, position, team, **extra):
        return str(security_db.players.insert_one({"name": f"{tag}_{suffix}", "position": position, "team": team, **extra}).inserted_id)

    ids = {"C": player("c", "C", "TOR"), "D": player("d", "D", "TOR"), "RW": player("rw", "RW", "MTL"),
           "LW": player("lw", "LW", "MTL", injury_status="IR"), "G": player("g", "G", team_code, player_type="goalie")}
    security_db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(my_team)}})   # creating a league also made an owner team
    security_db.teams.update_one({"_id": ObjectId(my_team)}, {"$set": {"roster": [ids["C"], ids["D"]]}})
    other_team = str(security_db.teams.insert_one({"league_id": league_id, "name": "Other", "roster": [ids["RW"]]}).inserted_id)
    security_db.watchlists.insert_one({"user_id": private_team["owner"]["id"], "league_id": league_id, "player_ids": [ids["LW"]]})
    security_db.trade_block_items.insert_one({"league_id": league_id, "player_id": ids["LW"], "team_id": other_team})
    security_db.waiver_claims.insert_one({"league_id": league_id, "player_id": ids["G"], "status": "pending", "team_id": my_team})
    try:
        yield {**private_team, "tag": tag, "team_code": team_code, "ids": ids, "other_team": other_team, "headers": private_team["owner"]["headers"]}
    finally:
        security_db.players.delete_many({"name": {"$regex": f"^{tag}"}})
        for collection in ("watchlists", "trade_block_items", "waiver_claims"):
            security_db[collection].delete_many({"league_id": league_id})


def _names(pool, headers=True, **params):
    response = requests.get(f"{API_URL}/api/players", headers=pool["headers"] if headers else {}, timeout=20,
                            params={"search": pool["tag"], "league_id": pool["league_id"], "limit": 50, **params})
    assert response.status_code == 200, response.text
    return {row["name"].removeprefix(pool["tag"] + "_") for row in response.json()["players"]}


def test_availability_filters_split_the_pool_by_who_owns_each_player(pool):
    assert _names(pool, availability="all") == {"c", "d", "rw", "lw", "g"}
    assert _names(pool, availability="free_agent") == {"lw", "g"}
    assert _names(pool, availability="owned") == {"c", "d", "rw"}


def test_owned_in_a_league_where_nobody_owns_anyone_is_empty(pool, security_db):
    security_db.teams.update_many({"league_id": pool["league_id"]}, {"$set": {"roster": []}})
    assert _names(pool, availability="owned") == set()
    assert _names(pool, availability="free_agent") == {"c", "d", "rw", "lw", "g"}


def test_watchlist_trade_block_and_waiver_filters_use_the_leagues_own_lists(pool, security_users):
    assert _names(pool, availability="watchlist") == {"lw"}
    assert _names(pool, availability="watchlist_or_own") == {"lw", "c", "d"}
    assert _names(pool, availability="trade_block") == {"lw"}
    assert _names(pool, availability="waivers") == {"g"}
    stranger = {"headers": security_users()["headers"], "tag": pool["tag"], "league_id": pool["league_id"]}
    assert _names(stranger, availability="watchlist") == set(), "someone else's watchlist is not mine"
    assert _names(pool, headers=False, availability="watchlist") == set(), "signed out: no watchlist"


def test_the_trade_block_and_waiver_filters_are_empty_when_nothing_is_listed(pool, security_db):
    security_db.trade_block_items.delete_many({"league_id": pool["league_id"]})
    security_db.waiver_claims.delete_many({"league_id": pool["league_id"]})
    security_db.watchlists.delete_many({"league_id": pool["league_id"]})
    assert _names(pool, availability="trade_block") == set()
    assert _names(pool, availability="waivers") == set()
    assert _names(pool, availability="watchlist") == set()
    assert _names(pool, availability="watchlist_or_own") == {"c", "d"}


def test_a_teams_roster_can_be_asked_for_alone_and_excluded_from_the_pool(pool):
    assert _names(pool, fantasy_team_id=pool["id"]) == {"c", "d"}
    assert _names(pool, fantasy_team_id=pool["id"], availability="owned") == {"c", "d"}
    assert _names(pool, exclude_team_id=pool["id"]) == {"rw", "lw", "g"}
    assert _names(pool, exclude_team_id=pool["id"], include_my_team="true") == {"c", "d", "rw", "lw", "g"}
    assert _names(pool, exclude_team_id=pool["id"], availability="free_agent") == {"lw", "g"}


def test_position_injury_and_nhl_team_filters(pool):
    assert _names(pool, position="W") == {"lw", "rw"}
    assert _names(pool, position="wing") == {"lw", "rw"}
    assert _names(pool, position="D") == {"d"}
    assert _names(pool, position="SKT") == {"c", "d", "rw", "lw"}
    assert _names(pool, position="G") == {"g"}
    assert _names(pool, injured="true") == {"lw"}
    assert _names(pool, injured="false") == {"c", "d", "rw", "g"}
    assert _names(pool, nhl_team="MTL") == {"rw", "lw"}


def test_search_matches_a_players_name_or_nhl_team(pool):
    assert _names(pool, search=f"{pool['tag']}_g") == {"g"}
    assert _names(pool, search=pool["team_code"]) == {"g"}, "the NHL team is searched too"
