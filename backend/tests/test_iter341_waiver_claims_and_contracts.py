"""Waiver claim lists (with anonymous pending claims), the claim cap check, and commissioner contract edits."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from routes import waivers
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

NOW = datetime.now(timezone.utc)


def call(method, path, who=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=who["headers"] if who else {}, timeout=20, **kw)


# ---------------------------------------------------------------- the cap check on a claim (pure)

def test_claim_prices_follow_the_players_production():
    hit = waivers._synth_player_cap_hit
    assert hit({"points": 0}) == 950_000 and hit({"points": 10}) == 1_500_000 and hit({"points": 30}) == 3_000_000
    assert hit({"points": 60}) == 6_000_000 and hit({"points": 100}) == 11_000_000
    assert hit({"points": 200}) == 13_500_000, "the price tops out at 13.5M"
    assert hit({"points": 70}) == 7_000_000
    cheap = hit({"points": 1, "position": "D"})
    assert 775_000 <= cheap <= 1_000_000
    assert hit({"position": "G", "player_type": "goalie"}) == 1_200_000


def test_a_claim_breaches_the_cap_only_when_the_league_has_one_and_the_drop_does_not_make_room():
    breach = waivers._claim_would_breach_cap
    star = {"points": 100}                                     # 11M
    assert breach({}, {"salary_used": 1e9}, star, None) == (False, 0, 0), "no cap, no breach"
    assert breach({"salary_cap_enabled": True, "salary_cap": 0}, {}, star, None) == (False, 0, 0)
    league = {"salary_cap_enabled": True, "salary_cap": 80_000_000}
    assert breach(league, {"salary_used": 70_000_000}, star, None) == (True, 81_000_000, 80_000_000)
    assert breach(league, {"salary_used": 60_000_000}, star, None) == (False, 71_000_000, 80_000_000)
    dropped = {"contract": {"salary": 5_000_000}}
    assert breach(league, {"salary_used": 70_000_000}, star, dropped) == (False, 76_000_000, 80_000_000)
    assert breach(league, {"salary_used": 70_000_000}, star, {"points": 100}) == (False, 70_000_000, 80_000_000), "a contract-less drop frees its estimated price"


# ---------------------------------------------------------------- listing claims

@pytest.fixture
def claims(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    rival, outsider = security_users(), security_users()
    rival_team = str(db.teams.insert_one({"league_id": league_id, "name": "Rivals", "owner_id": rival["id"], "roster": []}).inserted_id)
    def claim(team_id, owner, status="pending", age=0, name=""):
        db.waiver_claims.insert_one({"league_id": league_id, "team_id": team_id, "team_name": name, "owner_id": owner["id"], "player_id": "p" + uuid.uuid4().hex[:6],
                                     "status": status, "created_at": NOW - timedelta(minutes=age)})
    claim(private_team["id"], private_team["owner"], age=1, name="Mine")
    claim(rival_team, rival, age=2, name="Rivals")
    claim(rival_team, rival, status="processed", age=3, name="Rivals")
    yield {"db": db, "league_id": league_id, "me": private_team["owner"], "rival": rival, "outsider": outsider, "mine": private_team["id"], "theirs": rival_team}
    db.waiver_claims.delete_many({"league_id": league_id})


def test_members_see_their_leagues_claims_and_outsiders_do_not(claims):
    assert call("GET", "/waivers/claims").status_code == 401
    assert call("GET", "/waivers/claims", claims["outsider"], params={"league_id": claims["league_id"]}).status_code == 403
    body = call("GET", "/waivers/claims", claims["me"], params={"league_id": claims["league_id"]}).json()
    assert [c["team_name"] for c in body] == ["Mine", "Rivals", "Rivals"], "newest first"
    assert [c["status"] for c in call("GET", "/waivers/claims", claims["me"], params={"league_id": claims["league_id"], "status": "processed"}).json()] == ["processed"]
    mine = call("GET", "/waivers/claims", claims["me"], params={"league_id": claims["league_id"], "my_claims": "true"}).json()
    assert [c["team_name"] for c in mine] == ["Mine"]
    everywhere = call("GET", "/waivers/claims", claims["me"]).json()
    assert {c["league_id"] for c in everywhere} == {claims["league_id"]}
    assert call("GET", "/waivers/claims", claims["outsider"]).json() == []


def test_anonymous_pending_claims_hide_other_teams_from_everyone_but_the_commissioner(claims):
    db, league_id = claims["db"], claims["league_id"]
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"transactions_config": {"waiver": {"pending_visibility": "all_teams_anonymous"}}}})
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"commissioner_id": claims["outsider"]["id"]}})
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"co_commissioners": []}})
    as_rival = call("GET", "/waivers/claims", claims["rival"], params={"league_id": league_id})
    assert as_rival.status_code == 200
    rows = {c["team_id"]: c for c in as_rival.json()}
    assert rows[claims["theirs"]]["team_name"] == "Rivals" and rows[claims["theirs"]]["owner_id"] == claims["rival"]["id"], "your own claim is unmasked"
    assert rows[claims["mine"]]["team_name"].startswith("Team ") and rows[claims["mine"]]["owner_id"] is None
    as_commissioner = call("GET", "/waivers/claims", claims["outsider"], params={"league_id": league_id})
    assert as_commissioner.status_code == 200
    assert {c["team_name"] for c in as_commissioner.json()} == {"Mine", "Rivals"}, "the commissioner sees every name"


# ---------------------------------------------------------------- contract edits

@pytest.fixture
def contract(private_team, security_db, security_users):
    db = security_db
    player = str(db.players.insert_one({"name": f"Contracted {uuid.uuid4().hex[:6]}", "position": "C", "points": 10}).inserted_id)
    cid = str(db.contracts.insert_one({"league_id": private_team["league_id"], "team_id": private_team["id"], "player_id": player, "aav": 2_000_000,
                                       "status": "active", "years": 3}).inserted_id)
    db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"roster": [player]}})
    yield {"id": cid, "league_id": private_team["league_id"], "owner": private_team["owner"], "other": security_users(), "db": db, "player": player}
    db.contracts.delete_many({"league_id": private_team["league_id"]})
    db.players.delete_one({"_id": ObjectId(player)})


def test_only_the_commissioner_edits_a_contract_and_only_the_fields_sent_change(contract):
    path = f"/contracts/{contract['id']}"
    assert call("PUT", path, None, json={"aav": 1}).status_code == 401
    assert call("PUT", path, contract["other"], json={"aav": 1}).status_code == 403
    assert call("PUT", f"/contracts/{ObjectId()}", contract["owner"], json={"aav": 1}).status_code == 404
    done = call("PUT", path, contract["owner"], json={"aav": 2_500_000, "status": "terminated", "no_trade_clause": True, "no_move_clause": False})
    assert done.status_code == 200 and set(done.json()["updated"]) == {"aav", "status", "no_trade_clause", "no_move_clause"}
    row = contract["db"].contracts.find_one({"_id": ObjectId(contract["id"])})
    assert (row["aav"], row["status"], row["no_trade_clause"], row["no_move_clause"], row["years"]) == (2_500_000, "terminated", True, False, 3)
    assert call("PUT", path, contract["owner"], json={}).json()["updated"] == []
    assert call("PUT", path, contract["owner"], json={"aav": -1}).status_code == 422


def test_a_raise_that_pushes_the_team_over_a_salary_cap_is_refused(contract):
    db = contract["db"]
    db.leagues.update_one({"_id": ObjectId(contract["league_id"])}, {"$set": {"salary_cap_enabled": True, "salary_cap": 5_000_000}})
    path = f"/contracts/{contract['id']}"
    refused = call("PUT", path, contract["owner"], json={"aav": 9_000_000})
    assert refused.status_code == 400 and "salary cap" in refused.text
    assert db.contracts.find_one({"_id": ObjectId(contract["id"])})["aav"] == 2_000_000
    assert call("PUT", path, contract["owner"], json={"aav": 3_000_000}).status_code == 200
