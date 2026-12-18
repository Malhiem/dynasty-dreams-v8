"""Creating, editing, archiving, restoring and restarting a draft: who may, and what is kept or wiped."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, who=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=who["headers"] if who else {}, timeout=20, **kw)


@pytest.fixture
def desk(private_team, security_db, security_users):
    db, league_id = security_db, private_team["league_id"]
    db.teams.delete_many({"league_id": league_id, "_id": {"$ne": ObjectId(private_team["id"])}})
    co_commissioner = security_users()
    rival = security_users()
    rival_team = str(db.teams.insert_one({"league_id": league_id, "name": "Zeta", "owner_id": rival["id"], "co_owner_ids": [co_commissioner["id"]], "roster": []}).inserted_id)
    db.teams.update_one({"_id": ObjectId(private_team["id"])}, {"$set": {"name": "Alpha"}})
    db.leagues.update_one({"_id": ObjectId(league_id)}, {"$set": {"co_commissioners": [co_commissioner["id"]], "season": "2027-28"}})
    yield {"db": db, "league_id": league_id, "commissioner": private_team["owner"], "co": co_commissioner, "rival": rival, "stranger": security_users(),
           "team_a": private_team["id"], "team_b": rival_team}
    for coll in ("drafts", "draft_picks", "draft_restart_log", "notifications"):
        if coll == "notifications":
            db[coll].delete_many({"user_id": {"$in": [rival["id"], co_commissioner["id"]]}})
        else:
            db[coll].delete_many({"league_id": league_id})
    db.admin_user_actions.delete_many({"metadata.league_id": league_id})


def create(desk, who="commissioner", **fields):
    return call("POST", "/drafts", desk[who], json={"league_id": desk["league_id"], **fields})


def test_only_the_commissioner_creates_a_draft_and_rounds_must_fit_the_roster(desk):
    assert create(desk, "stranger").status_code == 403
    assert call("POST", "/drafts", None, json={"league_id": desk["league_id"]}).status_code == 401
    assert call("POST", "/drafts", desk["commissioner"], json={"league_id": str(ObjectId())}).status_code == 404
    too_long = create(desk, total_rounds=45)
    assert too_long.status_code == 422 and "roster capacity" in too_long.text
    assert create(desk, total_rounds=0).status_code == 422 and create(desk, time_per_pick=5).status_code == 422
    assert desk["db"].drafts.count_documents({"league_id": desk["league_id"]}) == 0
    desk["db"].leagues.update_one({"_id": ObjectId(desk["league_id"])}, {"$set": {"roster_spots": 30, "bench_spots": 8, "minors_spots": 4}})
    assert create(desk, total_rounds=40).status_code == 200, "a bigger roster allows more rounds"


def test_a_new_draft_is_named_ordered_by_team_notifies_managers_and_can_seed_pick_trading(desk):
    plain = create(desk, scheduled_time="2027-09-20T18:00:00Z", total_rounds=2, time_per_pick=120).json()
    assert plain["status"] == "scheduled" and plain["name"].endswith(" Draft") and plain["current_pick"] == 1
    assert len(plain["team_abbrs"]) == 2 and "team_map" not in plain and "picks_generated" not in plain
    stored = desk["db"].drafts.find_one({"_id": ObjectId(plain["_id"])})
    assert set(stored["team_map"]) == set(stored["team_abbrs"]) and stored["clock_timezone"]
    notified = desk["db"].notifications.find_one({"user_id": desk["rival"]["id"], "title": "Draft scheduled"})
    assert notified and "2027-09-20" in notified["message"]
    assert desk["db"].notifications.find_one({"user_id": desk["co"]["id"], "title": "Draft scheduled"}), "co-owners are told too"

    trading = create(desk, name="  Summer entry  ", total_rounds=3, pick_trading_enabled=True, trading_window_opens="immediately", draft_type="entry").json()
    assert trading["name"] == "Summer entry" and trading["picks_generated"] == 6
    rows = list(desk["db"].draft_picks.find({"draft_id": trading["_id"]}))
    assert len(rows) == 6 and {r["round"] for r in rows} == {1, 2, 3} and {r["year"] for r in rows} == {2027}
    later = create(desk, total_rounds=2, pick_trading_enabled=True, trading_window_opens="after_order").json()
    assert "picks_generated" not in later


def make_draft(desk, **fields):
    return str(desk["db"].drafts.insert_one({"league_id": desk["league_id"], "league_name": "L", "name": "Hand made", "status": "scheduled", "total_rounds": 2, "current_pick": 1,
                                              "team_abbrs": ["AAA", "ZZZ"], "team_map": {"AAA": {"id": desk["team_a"]}, "ZZZ": {"id": desk["team_b"]}}, "picks": [], **fields}).inserted_id)


def patch(desk, draft_id, who="commissioner", **body):
    return call("PATCH", f"/drafts/{draft_id}", desk[who], json=body)


def test_scheduled_drafts_can_be_edited_by_commissioners_within_limits(desk):
    draft_id = make_draft(desk)
    assert patch(desk, draft_id, "stranger", name="x").status_code == 403
    assert patch(desk, draft_id, "rival", name="x").status_code == 403
    assert call("PATCH", f"/drafts/{draft_id}", None, json={"name": "x"}).status_code == 401
    assert call("PATCH", "/drafts/bad", desk["commissioner"], json={"name": "x"}).status_code == 400
    assert call("PATCH", f"/drafts/{ObjectId()}", desk["commissioner"], json={"name": "x"}).status_code == 404
    assert patch(desk, draft_id, colour="red").status_code == 400, "no editable field given"
    for bad in ({"total_rounds": 0}, {"total_rounds": 101}, {"total_rounds": "many"}, {"time_per_pick": 10}, {"time_per_pick": "slow"},
                {"personal_pick_timer_seconds": 10}, {"personal_pick_timer_seconds": "fast"}):
        assert patch(desk, draft_id, **bad).status_code == 400, bad
    done = patch(desk, draft_id, "co", name="Renamed", time_per_pick="600", snake_draft=False, personal_pick_timer_seconds=0, colour="ignored")
    assert done.status_code == 200 and set(done.json()["updated_fields"]) == {"name", "time_per_pick", "snake_draft", "personal_pick_timer_seconds"}
    row = desk["db"].drafts.find_one({"_id": ObjectId(draft_id)})
    assert (row["name"], row["time_per_pick"], row["snake_draft"], row["personal_pick_timer_seconds"]) == ("Renamed", 600, False, None)
    assert "team_map" not in done.json()["draft"]
    assert patch(desk, draft_id, personal_pick_timer_seconds="3600").status_code == 200
    assert desk["db"].drafts.find_one({"_id": ObjectId(draft_id)})["personal_pick_timer_seconds"] == 3600
    desk["db"].drafts.update_one({"_id": ObjectId(draft_id)}, {"$set": {"status": "in_progress"}})
    started = patch(desk, draft_id, name="late")
    assert started.status_code == 400 and "Only scheduled drafts" in started.text


def test_changing_the_number_of_rounds_keeps_the_pick_rows_in_step_and_never_drops_traded_picks(desk):
    db = desk["db"]
    created = create(desk, total_rounds=3, pick_trading_enabled=True, trading_window_opens="immediately").json()
    draft_id = created["_id"]
    assert db.draft_picks.count_documents({"draft_id": draft_id}) == 6
    traded = db.draft_picks.find_one({"draft_id": draft_id, "round": 3})
    db.draft_picks.update_one({"_id": traded["_id"]}, {"$set": {"trade_history": [{"to": desk["team_b"]}]}})
    assert patch(desk, draft_id, total_rounds=1).status_code == 200
    left = list(db.draft_picks.find({"draft_id": draft_id}))
    assert sorted(r["round"] for r in left) == [1, 1, 3], "round 2 is dropped; the traded round-3 pick stays"
    assert patch(desk, draft_id, total_rounds=2).status_code == 200
    assert db.draft_picks.count_documents({"draft_id": draft_id, "round": 2}) == 2, "growing again re-seeds the missing round"


def test_archiving_and_restoring_a_draft_and_what_cannot_be_archived(desk):
    draft_id = make_draft(desk)
    assert call("DELETE", f"/drafts/{draft_id}", desk["rival"]).status_code == 403
    assert call("DELETE", "/drafts/bad", desk["commissioner"]).status_code == 400
    assert call("DELETE", f"/drafts/{ObjectId()}", desk["commissioner"]).status_code == 404
    assert call("POST", f"/drafts/{draft_id}/restore", desk["commissioner"]).status_code == 400, "not archived yet"
    gone = call("DELETE", f"/drafts/{draft_id}", desk["co"]).json()
    assert gone["status"] == "archived" and gone["archived_at"]
    assert call("POST", f"/drafts/{draft_id}/restore", desk["stranger"]).status_code == 403
    assert call("POST", "/drafts/bad/restore", desk["commissioner"]).status_code == 400
    assert call("POST", f"/drafts/{ObjectId()}/restore", desk["commissioner"]).status_code == 404
    assert call("POST", f"/drafts/{draft_id}/restore", desk["commissioner"]).status_code == 200
    row = desk["db"].drafts.find_one({"_id": ObjectId(draft_id)})
    assert row["status"] == "scheduled" and "archived_at" not in row
    assert desk["db"].admin_user_actions.count_documents({"metadata.draft_id": draft_id}) >= 1
    desk["db"].drafts.update_one({"_id": ObjectId(draft_id)}, {"$set": {"status": "completed"}})
    assert call("DELETE", f"/drafts/{draft_id}", desk["commissioner"]).status_code == 400


def test_a_restart_wipes_the_picks_and_the_drafted_players_from_every_roster(desk):
    db = desk["db"]
    db.teams.update_one({"_id": ObjectId(desk["team_a"])}, {"$set": {"roster": ["keep", "drafted-a"]}})
    db.teams.update_one({"_id": ObjectId(desk["team_b"])}, {"$set": {"roster": ["drafted-b"]}})
    draft_id = make_draft(desk, status="in_progress", current_pick=3, current_pick_started_at="2027-01-01T00:00:00Z", chat_messages=[{"text": "hi"}],
                          picks=[{"team": "AAA", "player_id": "drafted-a"}, {"team": "ZZZ", "player_id": "drafted-b", "team_id": desk["team_b"]}, {"team": "AAA", "player_id": None}])
    path = f"/drafts/{draft_id}/restart"
    assert call("POST", path, desk["rival"]).status_code == 403
    assert call("POST", "/drafts/bad/restart", desk["commissioner"]).status_code == 400
    assert call("POST", f"/drafts/{ObjectId()}/restart", desk["commissioner"]).status_code == 404
    done = call("POST", path, desk["co"]).json()
    assert done["status"] == "scheduled" and done["picks_wiped"] == 3
    row = db.drafts.find_one({"_id": ObjectId(draft_id)})
    assert row["picks"] == [] and row["current_pick"] == 1 and row["chat_messages"] == [] and "current_pick_started_at" not in row
    assert db.teams.find_one({"_id": ObjectId(desk["team_a"])})["roster"] == ["keep"]
    assert db.teams.find_one({"_id": ObjectId(desk["team_b"])})["roster"] == []
    log = db.draft_restart_log.find_one({"draft_id": draft_id})
    assert log["prior_current_pick"] == 3 and len(log["picks"]) == 3 and log["prior_status"] == "in_progress"
    assert db.admin_user_actions.find_one({"action": "draft_restart", "metadata.draft_id": draft_id})
    db.drafts.update_one({"_id": ObjectId(draft_id)}, {"$set": {"status": "archived"}})
    assert call("POST", path, desk["commissioner"]).status_code == 400
