"""Executing a trade between three teams: how each asset finds its new team, and what stops the whole trade."""
import uuid

from bson import ObjectId

from security_http_fixtures import private_team, security_db, security_users  # noqa: F401
from test_iter351_trade_execution_rules import deal, execute, player, roster  # noqa: F401


def third_team(deal):
    db = deal["db"]
    pid = str(db.players.insert_one({"name": f"Third {uuid.uuid4().hex[:6]}", "position": "C", "salary": 1_000_000}).inserted_id)
    team = str(db.teams.insert_one({"league_id": deal["league_id"], "name": "Thirds", "owner_id": deal["stranger"]["id"], "roster": [pid]}).inserted_id)
    deal["p"]["third"] = pid
    return team, pid


def party(team_id, name, sends, receives):
    return {"team_id": team_id, "team_name": name, "sends": sends, "receives": receives}


def test_three_teams_trade_players_and_a_pick_each_asset_goes_where_it_is_wanted(deal):
    db, p = deal["db"], deal["p"]
    third, third_player = third_team(deal)
    pick = deal["picks"]["their_r2"]
    parties = [
        party(deal["mine"], "Mine", [{"asset_type": "player", "player_id": p["mine_c"], "to_team_id": third}], [player(p["their_d"])]),
        party(deal["theirs"], "Theirs", [player(p["their_d"]), {"asset_type": "pick", "pick_id": pick}], [player(third_player)]),
        party(third, "Thirds", [player(third_player)], [player(p["mine_c"]), {"asset_type": "pick", "pick_id": pick}]),
    ]
    trade_id = deal["trade"]([], [], is_multi_party=True, parties=parties)
    done = execute(deal, trade_id)
    assert done.status_code == 200 and done.json()["executed"] is True, done.text
    assert done.json()["parties"] == ["Mine", "Theirs", "Thirds"]
    assert roster(deal, deal["mine"]) == {p["mine_d"], p["their_d"]}
    assert roster(deal, deal["theirs"]) == {p["their_c"], p["their_c2"], third_player}
    assert roster(deal, third) == {p["mine_c"]}
    moved_pick = db.draft_picks.find_one({"_id": ObjectId(pick)})
    assert moved_pick["current_team_id"] == third and moved_pick["trade_history"][0]["to_team_name"] == "Thirds"
    row = db.trades.find_one({"_id": ObjectId(trade_id)})
    assert row["status"] == "executed" and len(row["execution_moves"]) == 4
    assert db.activity_feed.find_one({"league_id": deal["league_id"], "description": "Multi-team trade executed: Mine ↔ Theirs ↔ Thirds"})
    assert db.teams.find_one({"_id": ObjectId(third)})["roster"] == [p["mine_c"]]
    db.teams.delete_one({"_id": ObjectId(third)})
    db.players.delete_one({"_id": ObjectId(third_player)})


def test_a_pick_named_only_by_year_and_round_is_matched_to_the_team_that_receives_that_round(deal):
    db, p = deal["db"], deal["p"]
    third, third_player = third_team(deal)
    parties = [
        party(deal["mine"], "Mine", [], []),
        party(deal["theirs"], "Theirs", [{"asset_type": "pick", "pick_year": 2027, "pick_round": "R2"}], []),
        party(third, "Thirds", [], [{"asset_type": "pick", "pick_year": 2027, "pick_round": "R2"}]),
    ]
    trade_id = deal["trade"]([], [], is_multi_party=True, parties=parties)
    answer = execute(deal, trade_id)
    assert answer.status_code == 200 and answer.json()["executed"] is True, answer.text
    assert db.draft_picks.find_one({"_id": ObjectId(deal["picks"]["their_r2"])})["current_team_id"] == third
    db.teams.delete_one({"_id": ObjectId(third)})
    db.players.delete_one({"_id": ObjectId(third_player)})


def test_an_asset_nobody_receives_stops_the_trade_before_the_rosters_change(deal):
    db, p = deal["db"], deal["p"]
    third, third_player = third_team(deal)
    parties = [
        party(deal["mine"], "Mine", [player(p["mine_c"])], []),
        party(deal["theirs"], "Theirs", [], [player(p["their_c"])]),
        party(third, "Thirds", [], []),
    ]
    trade_id = deal["trade"]([], [], is_multi_party=True, parties=parties)
    refused = execute(deal, trade_id)
    assert refused.status_code == 400 and "Trade recipient missing" in refused.text
    assert roster(deal, deal["mine"]) == {p["mine_c"], p["mine_d"]}
    assert db.trades.find_one({"_id": ObjectId(trade_id)})["status"] == "accepted"
    db.teams.delete_one({"_id": ObjectId(third)})
    db.players.delete_one({"_id": ObjectId(third_player)})


def test_a_party_whose_team_no_longer_exists_stops_the_trade(deal):
    db, p = deal["db"], deal["p"]
    third, third_player = third_team(deal)
    ghost = str(ObjectId())
    parties = [party(deal["mine"], "Mine", [], []), party(deal["theirs"], "Theirs", [], []), party(ghost, "Ghost", [], [])]
    trade_id = deal["trade"]([], [], is_multi_party=True, parties=parties)
    refused = execute(deal, trade_id)
    assert refused.status_code == 404 and ghost in refused.text
    db.teams.delete_one({"_id": ObjectId(third)})
    db.players.delete_one({"_id": ObjectId(third_player)})
