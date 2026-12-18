"""League entry fees: who sees the paid roll-up, and what the payment request refuses before any money or paid stamp is involved."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, user, **kw):
    return requests.request(method, f"{API_URL}/api/payments/league/{path}", headers=user["headers"], timeout=20, **kw)


def test_members_see_who_has_paid_and_strangers_do_not(private_team, security_users, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    manager, stranger = security_users(), security_users()
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"entry_fee": 25}})
    security_db.teams.delete_many({"league_id": league, "_id": {"$ne": ObjectId(private_team["id"])}})
    security_db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"payment_status": "SUCCEEDED", "payment_paid_by": commissioner["id"]}})
    second = security_db.teams.insert_one({"league_id": league, "name": "Unpaid", "owner_id": manager["id"], "roster": []}).inserted_id
    body = call("GET", f"{league}/status", manager).json()
    assert body["entry_fee"] == 25 and body["team_count"] == 2 and body["paid_count"] == 1 and body["unpaid_count"] == 1
    assert {t["team_name"]: t["paid"] for t in body["teams"]} == {"Security fixture team": True, "Unpaid": False}
    assert call("GET", f"{league}/status", stranger).status_code == 403
    assert call("GET", f"{ObjectId()}/status", commissioner).status_code in (403, 404)
    security_db.teams.delete_one({"_id": second})


def test_only_the_commissioner_starts_a_fee_payment_and_it_needs_a_fee_and_real_teams(private_team, security_users, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    manager = security_users()
    security_db.teams.insert_one({"league_id": league, "name": "Manager Club", "owner_id": manager["id"], "roster": []})
    assert call("POST", f"{league}/intent", manager, json={"full": True}).status_code == 403
    assert call("POST", f"{league}/intent", commissioner, json={"full": True}).json()["detail"] == "This league has no entry fee configured"
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"entry_fee": 20}})
    assert call("POST", f"{league}/intent", commissioner, json={}).json()["detail"] == "Provide team_ids or set full=true"
    assert "None of the supplied team_ids" in call("POST", f"{league}/intent", commissioner, json={"team_ids": [str(ObjectId())]}).json()["detail"]
    security_db.teams.update_many({"league_id": league}, {"$set": {"payment_status": "paid"}})
    nothing = call("POST", f"{league}/intent", commissioner, json={"full": True}).json()
    assert nothing["covered_count"] == 0 and nothing["amount_cents"] == 0 and nothing["message"].startswith("Nothing to pay")
    assert security_db.payment_transactions.count_documents({"league_id": league}) == 0
