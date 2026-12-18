"""Commissioner-granted bonus draft picks: who may manage them, where they land and what shifts."""
import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _team(db, league_id, name, owner):
    return str(db.teams.insert_one({
        "league_id": league_id, "name": name, "owner_id": owner["id"], "owner_name": owner["username"],
        "roster": [], "lineup": {}, "wins": 0, "losses": 0, "ties": 0, "points_for": 0, "points_against": 0}).inserted_id)


@pytest.fixture
def draft(private_team, security_db, security_users):
    """A 2-team, 3-round draft. Team AAA is in team_map; team BBB is found by its name."""
    db, league_id, owner = security_db, private_team["league_id"], private_team["owner"]
    db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"name": "AAA Fixture"}})
    other = _team(db, league_id, "BBB Fixture", owner)
    draft_id = str(db.drafts.insert_one({
        "league_id": league_id, "status": "scheduled", "picks": [], "total_rounds": 3, "current_pick": 1,
        "team_abbrs": ["AAA", "BBB"], "team_map": {"AAA": {"id": private_team["id"]}},
        "pick_trading_enabled": True, "year": 2026}).inserted_id)
    member = security_users()
    db.teams.insert_one({"league_id": league_id, "name": "CCC Member", "owner_id": member["id"], "roster": []})
    try:
        yield {"id": draft_id, "league_id": league_id, "team": private_team["id"], "other": other, "db": db,
               "commissioner": owner["headers"], "member": member["headers"], "stranger": security_users()["headers"]}
    finally:
        db.draft_picks.delete_many({"draft_id": draft_id})
        db.drafts.delete_one({"_id": ObjectId(draft_id)})
        db.teams.delete_many({"league_id": league_id})


def _url(draft, suffix=""):
    return f"{API_URL}/api/drafts/{draft['id']}/bonus-picks{suffix}"


def _add(draft, **body):
    payload = {"team_id": draft["team"], "bonus_kind": "compensation", "position_mode": "end_of_round", "after_round": 1}
    payload.update(body)
    return requests.post(_url(draft), json=payload, headers=draft["commissioner"], timeout=20)


def test_only_the_commissioner_manages_bonus_picks(draft):
    body = {"team_id": draft["team"], "bonus_kind": "expansion", "position_mode": "overall", "overall_position": 1}
    for method, url, json in (("get", _url(draft), None), ("post", _url(draft), body), ("delete", _url(draft, "/x"), None)):
        assert getattr(requests, method)(url, json=json, timeout=20).status_code == 401
        assert getattr(requests, method)(url, json=json, headers=draft["stranger"], timeout=20).status_code == 403
        assert getattr(requests, method)(url, json=json, headers=draft["member"], timeout=20).status_code == 403
    assert draft["db"].drafts.find_one({"_id": ObjectId(draft["id"])}).get("bonus_picks") in (None, [])


def test_an_unknown_draft_is_a_404(draft):
    url = f"{API_URL}/api/drafts/000000000000000000000001/bonus-picks"
    assert requests.get(url, headers=draft["commissioner"], timeout=20).status_code == 404


def test_an_end_of_round_pick_slots_in_after_the_round_and_later_ones_queue_behind_it(draft):
    first = _add(draft, after_round=1, note="  make-good  ", bonus_kind="compensation")
    assert first.status_code == 200, first.text
    entry = first.json()["bonus_pick"]
    assert entry["overall"] == 3 and entry["team_abbr"] == "AAA" and entry["note"] == "make-good"  # round 1 of 2 teams ends at 2
    second = _add(draft, team_id=draft["other"], after_round=1, bonus_kind="expansion").json()["bonus_pick"]
    assert second["overall"] == 4 and second["team_abbr"] == "BBB"  # found by team name
    listed = requests.get(_url(draft), headers=draft["commissioner"], timeout=20).json()["bonus_picks"]
    assert [b["overall"] for b in listed] == [3, 4]
    rows = list(draft["db"].draft_picks.find({"draft_id": draft["id"], "is_bonus": True}).sort("overall", 1))
    assert [r["overall"] for r in rows] == [3, 4] and rows[0]["bonus_kind"] == "compensation" and rows[0]["round"] is None


def test_an_overall_pick_pushes_the_picks_behind_it_back_by_one(draft):
    a = _add(draft, position_mode="overall", overall_position=5, after_round=None).json()["bonus_pick"]
    assert a["overall"] == 5
    b = _add(draft, position_mode="overall", overall_position=5, after_round=None, tradeable=False).json()["bonus_pick"]
    listed = requests.get(_url(draft), headers=draft["commissioner"], timeout=20).json()["bonus_picks"]
    assert [(x["id"], x["overall"]) for x in listed] == [(b["id"], 5), (a["id"], 6)]
    picks = list(draft["db"].draft_picks.find({"draft_id": draft["id"], "is_bonus": True}).sort("overall", 1))
    assert [p["overall"] for p in picks] == [5, 6] and picks[0]["tradeable"] is False


@pytest.mark.parametrize("body,expected", [
    ({"after_round": None}, 422),                                                    # end_of_round needs a round
    ({"after_round": 0}, 422), ({"after_round": 4}, 422),                           # outside 1..3
    ({"position_mode": "overall", "after_round": None}, 422),                       # overall needs a position
    ({"position_mode": "overall", "overall_position": 0, "after_round": None}, 422),
    ({"position_mode": "overall", "overall_position": 8, "after_round": None}, 422),  # 6 base picks + 1
    ({"team_id": "not-an-id"}, 422),
    ({"team_id": "000000000000000000000001"}, 422),                                 # no such team
    ({"bonus_kind": "gift"}, 422),
])
def test_bad_bonus_pick_requests_are_rejected_and_change_nothing(draft, body, expected):
    assert _add(draft, **body).status_code == expected
    assert draft["db"].drafts.find_one({"_id": ObjectId(draft["id"])}).get("bonus_picks") in (None, [])


def test_a_team_from_another_league_is_refused(draft, security_users):
    db = draft["db"]
    other_league = db.leagues.insert_one({"name": "TEST_other", "commissioner_id": "x", "is_private": True}).inserted_id
    foreign = db.teams.insert_one({"league_id": str(other_league), "name": "AAA elsewhere", "owner_id": "x"}).inserted_id
    try:
        response = _add(draft, team_id=str(foreign))
        assert response.status_code == 422 and "does not belong" in response.text
    finally:
        db.teams.delete_one({"_id": foreign})
        db.leagues.delete_one({"_id": other_league})


def test_a_team_with_no_abbreviation_in_the_draft_is_refused(draft):
    draft["db"].teams.update_one({"_id": ObjectId(draft["other"])}, {"$set": {"name": "Zed Fixture"}})
    response = _add(draft, team_id=draft["other"])
    assert response.status_code == 422 and "abbreviation" in response.text


def test_a_draft_with_no_teams_cannot_take_bonus_picks(draft):
    draft["db"].drafts.update_one({"_id": ObjectId(draft["id"])}, {"$set": {"team_abbrs": []}})
    assert _add(draft).status_code == 422


def test_a_live_draft_refuses_picks_that_are_already_behind_it(draft):
    draft["db"].drafts.update_one({"_id": ObjectId(draft["id"])}, {"$set": {"status": "active", "current_pick": 4}})
    behind = _add(draft, position_mode="overall", overall_position=4, after_round=None)
    assert behind.status_code == 409
    ahead = _add(draft, position_mode="overall", overall_position=5, after_round=None)
    assert ahead.status_code == 200


def test_removing_a_bonus_pick_closes_the_gap(draft):
    first = _add(draft, position_mode="overall", overall_position=2, after_round=None).json()["bonus_pick"]
    second = _add(draft, position_mode="overall", overall_position=6, after_round=None).json()["bonus_pick"]
    assert requests.delete(_url(draft, "/nope"), headers=draft["commissioner"], timeout=20).status_code == 404
    deleted = requests.delete(_url(draft, f"/{first['id']}"), headers=draft["commissioner"], timeout=20)
    assert deleted.status_code == 200 and deleted.json()["deleted"] == first["id"]
    left = deleted.json()["bonus_picks"]
    assert [(b["id"], b["overall"]) for b in left] == [(second["id"], 5)]
    assert [p["overall"] for p in draft["db"].draft_picks.find({"draft_id": draft["id"], "is_bonus": True})] == [5]


def test_a_bonus_pick_the_draft_has_reached_cannot_be_removed(draft):
    pick = _add(draft, position_mode="overall", overall_position=3, after_round=None).json()["bonus_pick"]
    draft["db"].drafts.update_one({"_id": ObjectId(draft["id"])}, {"$set": {"status": "active", "current_pick": 3}})
    assert requests.delete(_url(draft, f"/{pick['id']}"), headers=draft["commissioner"], timeout=20).status_code == 409


def test_without_pick_trading_no_trade_rows_are_made(draft):
    draft["db"].drafts.update_one({"_id": ObjectId(draft["id"])}, {"$set": {"pick_trading_enabled": False}})
    pick = _add(draft).json()["bonus_pick"]
    assert draft["db"].draft_picks.count_documents({"draft_id": draft["id"]}) == 0
    assert requests.delete(_url(draft, f"/{pick['id']}"), headers=draft["commissioner"], timeout=20).status_code == 200
