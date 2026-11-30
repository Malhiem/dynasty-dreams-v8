"""Trade reads are member-only, and the pending pick-trade list carries what
the Trades screen needs to show, accept, decline and edit a trade."""
import requests

from security_http_fixtures import API_URL, security_db, security_users, private_team  # noqa: F401


def test_trade_list_and_detail_need_membership(private_team, security_users):
    lid, outsider, owner = private_team["league_id"], security_users(), private_team["owner"]
    url = f"{API_URL}/api/trades?league_id={lid}"
    assert requests.get(url, timeout=20).status_code == 401
    assert requests.get(url, headers=outsider["headers"], timeout=20).status_code == 403
    assert requests.get(url, headers=owner["headers"], timeout=20).status_code == 200
    # Unscoped listing never includes other leagues' trades.
    rows = requests.get(f"{API_URL}/api/trades", headers=outsider["headers"], timeout=20)
    assert rows.status_code == 200 and rows.json() == []
    assert requests.get(f"{API_URL}/api/trades", timeout=20).status_code == 401


def test_trade_detail_is_member_only(private_team, security_users, security_db):
    from bson import ObjectId
    lid, outsider, owner = private_team["league_id"], security_users(), private_team["owner"]
    tid = str(security_db.trades.insert_one({"league_id": lid, "status": "pending", "assets_offered": [],
                                              "assets_requested": []}).inserted_id)
    u = f"{API_URL}/api/trades/{tid}"
    assert requests.get(u, timeout=20).status_code == 401
    assert requests.get(u, headers=outsider["headers"], timeout=20).status_code == 403
    assert requests.get(u, headers=owner["headers"], timeout=20).status_code == 200
    assert requests.get(f"{API_URL}/api/trades/not-an-id", headers=owner["headers"], timeout=20).status_code == 400


def test_pending_list_has_assets_names_and_involvement(private_team, security_users, security_db):
    lid, owner, outsider = private_team["league_id"], private_team["owner"], security_users()
    other = security_db.teams.insert_one({"league_id": lid, "name": "Other Team", "owner_id": "someone-else",
                                           "roster": []}).inserted_id
    mine = private_team["id"]
    security_db.trades.insert_one({
        "league_id": lid, "proposer_team_id": str(other), "receiver_team_id": mine,
        "proposer_assets": [{"type": "pick", "year": 2027, "round": 1}], "receiver_assets": [],
        "status": "pending_acceptance", "awaiting_team_id": mine, "is_in_draft_pick_trade": True,
        "votes": {"approve": 0, "veto": 0, "voters": [], "choices": {}}, "revision": 2,
    })
    r = requests.get(f"{API_URL}/api/drafts/{lid}/pick-trades/pending", headers=owner["headers"], timeout=20)
    assert r.status_code == 200, r.text
    row = r.json()["pending"][0]
    assert row["can_respond"] is True and row["involves_me"] is True
    assert row["proposer_team_name"] == "Other Team" and row["revision"] == 2
    assert row["proposer_assets"][0]["round"] == 1
