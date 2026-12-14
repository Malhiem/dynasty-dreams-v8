"""Commissioner draft corrections (undo, single-pick undo, swap) and the draft roster/salary routes."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def _players(db, n):
    return [str(db.players.insert_one({"name": f"TEST_iter312_{i}", "position": "C", "team": "TOR", "player_type": "skater"}).inserted_id)
            for i in range(n)]


def _draft(db, private_team, picks_made=3, member=None):
    """An active 2-team draft where the pick order is: commissioner's team, fixture team, commissioner's team..."""
    league_id = private_team["league_id"]
    teams = list(db.teams.find({"league_id": league_id}))
    assert len(teams) >= 2
    first, second = teams[0], teams[1]
    first.update(abbr="AAA"), second.update(abbr="BBB")
    for t, abbr in ((first, "AAA"), (second, "BBB")):
        db.teams.update_one({"_id": t["_id"]}, {"$set": {"abbr": abbr, "roster": []}})
    players = _players(db, picks_made + 2)
    order = ["AAA", "BBB"]
    picks = []
    for n in range(1, picks_made + 1):
        abbr = order[(n - 1) % 2]
        team = first if abbr == "AAA" else second
        picks.append({"overall": n, "team": abbr, "team_id": str(team["_id"]), "player_id": players[n - 1],
                      "player": {"name": f"TEST_iter312_{n - 1}"}})
        db.teams.update_one({"_id": team["_id"]}, {"$push": {"roster": players[n - 1]}})
    draft_id = db.drafts.insert_one({
        "league_id": league_id, "status": "active", "draft_started": True, "snake_draft": False,
        "team_abbrs": ["AAA", "BBB"], "team_map": {"AAA": {"id": str(first["_id"]), "name": "A"}, "BBB": {"id": str(second["_id"]), "name": "B"}},
        "total_rounds": 5, "current_pick": picks_made + 1, "picks": picks, "chat_messages": [],
    }).inserted_id
    return {"id": str(draft_id), "players": players, "first": str(first["_id"]), "second": str(second["_id"])}


def _cleanup(db, draft):
    db.drafts.delete_one({"_id": ObjectId(draft["id"])})
    db.players.delete_many({"_id": {"$in": [ObjectId(p) for p in draft["players"]]}})
    db.draft_undo_audit.delete_many({"draft_id": draft["id"]})


def _roster(db, team_id):
    return db.teams.find_one({"_id": ObjectId(team_id)})["roster"]


def test_undo_rewinds_the_latest_picks_and_takes_the_players_off_the_rosters(private_team, security_db):
    draft = _draft(security_db, private_team, picks_made=3)
    h = private_team["owner"]["headers"]
    try:
        response = requests.post(f"{API_URL}/api/drafts/{draft['id']}/undo", json={"count": 2}, headers=h, timeout=20)
        assert response.status_code == 200, response.text
        assert response.json()["undone"] == 2 and response.json()["current_pick"] == 2
        row = security_db.drafts.find_one({"_id": ObjectId(draft["id"])})
        assert [p["overall"] for p in row["picks"]] == [1] and row["current_pick"] == 2
        assert "undid 2 picks" in row["chat_messages"][-1]["text"]
        assert _roster(security_db, draft["first"]) == [draft["players"][0]]
        assert _roster(security_db, draft["second"]) == []
        # asking for more than exist only removes what is there; the pointer never drops below 1
        again = requests.post(f"{API_URL}/api/drafts/{draft['id']}/undo", json={"count": 50}, headers=h, timeout=20)
        assert again.json()["undone"] == 1 and again.json()["current_pick"] == 1
        empty = requests.post(f"{API_URL}/api/drafts/{draft['id']}/undo", json={}, headers=h, timeout=20)
        assert empty.status_code == 400
    finally:
        _cleanup(security_db, draft)


def test_undo_is_for_commissioners_and_validates_the_request(private_team, security_users, security_db):
    draft = _draft(security_db, private_team)
    url = f"{API_URL}/api/drafts/{draft['id']}/undo"
    try:
        assert requests.post(url, json={"count": 1}, timeout=20).status_code == 401
        assert requests.post(url, json={"count": 1}, headers=security_users()["headers"], timeout=20).status_code == 403
        assert requests.post(url, json={"count": 0}, headers=private_team["owner"]["headers"], timeout=20).status_code == 422
        assert requests.post(f"{API_URL}/api/drafts/{ObjectId()}/undo", json={"count": 1}, headers=private_team["owner"]["headers"], timeout=20).status_code == 404
        assert len(security_db.drafts.find_one({"_id": ObjectId(draft["id"])})["picks"]) == 3
    finally:
        _cleanup(security_db, draft)


def test_undoing_one_pick_by_number_needs_opt_in_when_later_picks_exist(private_team, security_users, security_db):
    draft = _draft(security_db, private_team, picks_made=3)
    h = private_team["owner"]["headers"]
    url = lambda n: f"{API_URL}/api/drafts/{draft['id']}/picks/{n}/undo"  # noqa: E731
    try:
        assert requests.post(url(2), json={}, timeout=20).status_code == 401
        assert requests.post(url(2), json={}, headers=security_users()["headers"], timeout=20).status_code == 403
        assert requests.post(url(9), json={}, headers=h, timeout=20).status_code == 404
        blocked = requests.post(url(2), json={}, headers=h, timeout=20)
        assert blocked.status_code == 409 and "allow_cascade" in blocked.text
        assert len(security_db.drafts.find_one({"_id": ObjectId(draft["id"])})["picks"]) == 3
        latest = requests.post(url(3), json={"reason": "wrong player"}, headers=h, timeout=20)
        assert latest.status_code == 200, latest.text
        assert latest.json()["removed_count"] == 1 and latest.json()["cascade"] is False and latest.json()["current_pick"] == 3
        audit = security_db.draft_undo_audit.find_one({"draft_id": draft["id"]})
        assert audit["reason"] == "wrong player" and audit["pick_number"] == 3
        cascade = requests.post(url(1), json={"allow_cascade": True}, headers=h, timeout=20)
        assert cascade.status_code == 200 and cascade.json()["removed_count"] == 2
        row = security_db.drafts.find_one({"_id": ObjectId(draft["id"])})
        assert row["picks"] == [] and row["current_pick"] == 1
        assert _roster(security_db, draft["first"]) == [] and _roster(security_db, draft["second"]) == []
        assert requests.post(url(1), json={}, headers=h, timeout=20).status_code == 400  # nothing left
    finally:
        _cleanup(security_db, draft)


def test_swapping_a_pick_replaces_the_player_on_that_team_only(private_team, security_users, security_db):
    draft = _draft(security_db, private_team, picks_made=2)
    h = private_team["owner"]["headers"]
    spare = draft["players"][2]
    url = lambda n: f"{API_URL}/api/drafts/{draft['id']}/picks/{n}"  # noqa: E731
    try:
        assert requests.patch(url(1), json={"new_player_id": spare}, timeout=20).status_code == 401
        assert requests.patch(url(1), json={"new_player_id": spare}, headers=security_users()["headers"], timeout=20).status_code == 403
        assert requests.patch(url(7), json={"new_player_id": spare}, headers=h, timeout=20).status_code == 404
        assert requests.patch(url(1), json={"new_player_id": str(ObjectId())}, headers=h, timeout=20).status_code == 404
        taken = requests.patch(url(1), json={"new_player_id": draft["players"][1]}, headers=h, timeout=20)
        assert taken.status_code == 400 and "already drafted" in taken.text
        response = requests.patch(url(1), json={"new_player_id": spare}, headers=h, timeout=30)
        assert response.status_code == 200, response.text
        assert response.json()["pick"]["player_id"] == spare and response.json()["pick"]["swapped_at"]
        assert _roster(security_db, draft["first"]) == [spare]
        assert _roster(security_db, draft["second"]) == [draft["players"][1]]
        row = security_db.drafts.find_one({"_id": ObjectId(draft["id"])})
        assert row["picks"][0]["player_id"] == spare and row["picks"][1]["player_id"] == draft["players"][1]
        assert row["current_pick"] == 3 and "swapped pick #1" in row["chat_messages"][-1]["text"]
    finally:
        _cleanup(security_db, draft)


def test_draft_roster_status_lists_every_team_and_who_may_edit_which(private_team, security_users, security_db):
    draft = _draft(security_db, private_team, picks_made=2)
    url = f"{API_URL}/api/drafts/{draft['id']}/roster-status"
    try:
        assert requests.get(url, timeout=20).status_code == 401
        assert requests.get(url, headers=security_users()["headers"], timeout=20).status_code in (403, 404)
        assert requests.get(f"{API_URL}/api/drafts/not-an-id/roster-status", headers=private_team["owner"]["headers"], timeout=20).status_code == 400
        assert requests.get(f"{API_URL}/api/drafts/{ObjectId()}/roster-status", headers=private_team["owner"]["headers"], timeout=20).status_code == 404
        response = requests.get(url, headers=private_team["owner"]["headers"], timeout=30)
        assert response.status_code == 200, response.text
        body = response.json()
        assert {t["team_id"] for t in body["teams"]} >= {draft["first"], draft["second"]}
        assert all(t["can_edit"] for t in body["teams"])  # the commissioner may edit every team
        assert body["my_team_id"] in {draft["first"], draft["second"]} and body["version"]
    finally:
        _cleanup(security_db, draft)


def test_salary_eligibility_answers_for_the_team_on_the_clock(private_team, security_users, security_db):
    draft = _draft(security_db, private_team, picks_made=2)
    url = f"{API_URL}/api/drafts/{draft['id']}/salary-eligibility"
    h = private_team["owner"]["headers"]
    try:
        assert requests.post(url, json={"player_ids": []}, timeout=20).status_code == 401
        assert requests.post(url, json={"player_ids": ["x"] * 201}, headers=h, timeout=20).status_code == 422
        response = requests.post(url, json={"player_ids": draft["players"][2:]}, headers=h, timeout=30)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["team_id"] == draft["first"] and body["current_pick"] == 3  # pick 3 belongs to AAA
        assert set(body["players"]) == set(draft["players"][2:])
        # nobody on the clock → nothing to evaluate
        security_db.drafts.update_one({"_id": ObjectId(draft["id"])}, {"$set": {"team_map": {}}})
        assert requests.post(url, json={"player_ids": draft["players"]}, headers=h, timeout=20).json()["players"] == {}
    finally:
        _cleanup(security_db, draft)


def test_roster_move_is_limited_to_owners_and_commissioners_and_to_their_own_players(private_team, security_users, security_db):
    draft = _draft(security_db, private_team, picks_made=2)
    url = f"{API_URL}/api/drafts/{draft['id']}/roster-move"
    h = private_team["owner"]["headers"]
    mine = {"team_id": draft["first"], "player_id": draft["players"][0], "destination": "bench"}
    try:
        assert requests.post(url, json=mine, timeout=20).status_code == 401
        assert requests.post(url, json=mine, headers=security_users()["headers"], timeout=20).status_code in (403, 404)
        assert requests.post(url, json={**mine, "team_id": "bad"}, headers=h, timeout=20).status_code == 400
        assert requests.post(url, json={**mine, "team_id": str(ObjectId())}, headers=h, timeout=20).status_code == 404
        not_mine = requests.post(url, json={**mine, "player_id": draft["players"][1]}, headers=h, timeout=20)
        assert not_mine.status_code == 400 and "not owned" in not_mine.text
        bad_slot = requests.post(url, json={**mine, "destination": "NOPE"}, headers=h, timeout=20)
        assert bad_slot.status_code == 400 and "Invalid player or destination" in bad_slot.text
        before = security_db.teams.find_one({"_id": ObjectId(draft["first"])}).get("lineup")
        response = requests.post(url, json={**mine, "destination": "ACT"}, headers=h, timeout=30)
        assert response.status_code == 200, response.text
        assert response.json()["team"]["team_id"] == draft["first"] and response.json()["salary_validation"]["allowed"]
        lineup = security_db.teams.find_one({"_id": ObjectId(draft["first"])})["lineup"]
        assert lineup != before and lineup[draft["players"][0]]["slot"] == "ACT"
        assert security_db.league_audit.find_one({"action": "draft_roster_move", "team_id": draft["first"], "destination": "ACT"})
    finally:
        security_db.league_audit.delete_many({"action": "draft_roster_move", "team_id": draft["first"]})
        _cleanup(security_db, draft)
