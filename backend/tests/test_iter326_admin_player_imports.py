"""Admin player database: CSV imports (preview then commit, and the one-step import) and bulk actions."""
import uuid

import pytest
import requests
from bson import ObjectId

from routes.admin_players import _validate_csv_row
from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

HEADER = "nhl_id,name,position,team,age,birth_date,is_prospect,cap_hit\n"


@pytest.fixture
def admin(security_users, security_db):
    user = security_users()
    security_db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": {"role": "admin"}})
    tag = uuid.uuid4().hex[:8]
    try:
        yield {**user, "tag": tag}
    finally:
        security_db.players.delete_many({"name": {"$regex": f"^Csvtest{tag}"}})
        security_db.player_admin_audit.delete_many({"actor_id": user["id"]})


def _post(path, admin, **kwargs):
    return requests.post(f"{API_URL}/api/admin/players{path}", headers=admin["headers"], timeout=20, **kwargs)


def _upload(path, admin, text, **kwargs):
    return _post(path, admin, files={"file": ("players.csv", text.encode(), "text/csv")}, **kwargs)


# ---------------------------------------------------------------- the row checks

@pytest.mark.parametrize("row, message", [
    ({"name": "No Team"}, "nhl_id OR (name + team)"),
    ({"nhl_id": "1", "position": "X"}, "invalid position 'X'"),
    ({"nhl_id": "1", "age": "old"}, "'age' must be numeric"),
    ({"nhl_id": "1", "age": "14"}, "age 14 out of range"),
    ({"nhl_id": "1", "age": "61"}, "age 61 out of range"),
    ({"nhl_id": "1", "is_prospect": "maybe"}, "must be true/false"),
])
def test_a_bad_csv_row_says_what_is_wrong(row, message):
    clean, errors = _validate_csv_row(0, row)
    assert any(message in e for e in errors), errors


def test_a_good_csv_row_is_cleaned_and_unknown_columns_are_dropped():
    clean, errors = _validate_csv_row(0, {"nhl_id": "7", "name": "A B", "team": "TOR", "age": "27.0", "is_prospect": "Yes",
                                            "cap_hit": "1500000", "password_hash": "x", "goals": ""})
    assert errors == []
    assert clean == {"nhl_id": "7", "name": "A B", "team": "TOR", "age": 27, "is_prospect": True, "cap_hit": 1500000}
    assert _validate_csv_row(0, {"nhl_id": "7", "is_prospect": "0"})[0]["is_prospect"] is False


# ---------------------------------------------------------------- preview then commit

def test_only_platform_admins_can_use_the_csv_and_bulk_tools(security_users):
    manager = security_users()
    for path in ("/csv/commit", "/bulk", "/refresh"):
        assert _post(path, manager, json={}).status_code in (403, 422)
    assert requests.get(f"{API_URL}/api/admin/players/csv/template", headers=manager["headers"], timeout=10).status_code == 403
    assert _post("/csv/preview", manager, files={"file": ("x.csv", b"a", "text/csv")}).status_code == 403


def test_the_csv_preview_counts_rows_and_flags_the_bad_ones_without_writing(admin, security_db):
    name = f"Csvtest{admin['tag']}"
    text = HEADER + f"id-{name}-1,{name} One,C,TOR,25,1999-01-01,false,1000000\n" + f",{name} Bad,Q,TOR,25,,,\n"
    body = _upload("/csv/preview", admin, text).json()
    assert body["totals"] == {"read": 2, "valid": 1, "errors": 1}
    assert [r["valid"] for r in body["rows"]] == [True, False]
    assert body["truncated_preview"] is False and body["row_cap_reached"] is False
    assert security_db.players.count_documents({"name": {"$regex": f"^{name}"}}) == 0, "a preview never writes"


def test_a_commit_writes_the_chosen_valid_rows_once_and_audits_it(admin, security_db):
    name = f"Csvtest{admin['tag']}"
    text = (HEADER
            + f"id-{name}-1,{name} One,C,TOR,25,1999-01-01,false,1000000\n"
            + f"id-{name}-2,{name} Two,D,TOR,26,1998-05-05,false,900000\n"
            + f",{name} Bad,Q,TOR,25,,,\n")
    token = _upload("/csv/preview", admin, text).json()["preview_token"]

    result = _post("/csv/commit", admin, json={"preview_token": token, "apply_indices": [0, 2], "note": "spring import"}).json()
    assert result["upserted"] == 1 and result["skipped_invalid"] == 1 and result["note"] == "spring import"
    assert security_db.players.find_one({"name": f"{name} One"})["cap_hit"] == 1000000
    assert security_db.players.find_one({"name": f"{name} Two"}) is None, "row 1 was not in the chosen indices"
    assert security_db.player_admin_audit.find_one({"actor_id": admin["id"], "action": "refresh"})["note"] == "spring import"
    assert _post("/csv/commit", admin, json={"preview_token": token}).status_code == 410, "a preview can only be committed once"


def test_a_commit_updates_an_existing_player_without_needing_a_birth_date(admin, security_db):
    name = f"Csvtest{admin['tag']}"
    security_db.players.insert_one({"name": f"{name} Old", "nhl_id": f"id-{name}", "team": "TOR", "position": "C", "cap_hit": 1})
    text = "nhl_id,cap_hit\n" + f"id-{name},2500000\n"
    token = _upload("/csv/preview", admin, text).json()["preview_token"]
    assert _post("/csv/commit", admin, json={"preview_token": token}).json()["upserted"] == 1
    assert security_db.players.find_one({"nhl_id": f"id-{name}"})["cap_hit"] == 2500000


def test_a_new_player_without_a_birth_date_is_skipped_with_the_reason(admin, security_db):
    name = f"Csvtest{admin['tag']}"
    token = _upload("/csv/preview", admin, "nhl_id,name,team,position\n" + f"id-{name},{name} Nodob,TOR,C\n").json()["preview_token"]
    result = _post("/csv/commit", admin, json={"preview_token": token}).json()
    assert result["upserted"] == 0 and result["skipped_invalid"] == 1
    assert result["errors"] and name in result["errors"][0]
    assert security_db.players.find_one({"name": f"{name} Nodob"}) is None


def test_another_admin_cannot_use_my_preview_token(admin, security_users, security_db):
    other = security_users()
    security_db.users.update_one({"_id": ObjectId(other["id"])}, {"$set": {"role": "admin"}})
    token = _upload("/csv/preview", admin, HEADER).json()["preview_token"]
    assert _post("/csv/commit", other, json={"preview_token": token}).status_code == 403
    assert _post("/csv/commit", admin, json={"preview_token": "unknown"}).status_code == 410


def test_the_template_round_trips_through_the_preview_with_the_comment_row_skipped(admin):
    template = requests.get(f"{API_URL}/api/admin/players/csv/template", headers=admin["headers"], timeout=10)
    assert template.headers["content-type"].startswith("text/csv")
    totals = _upload("/csv/preview", admin, template.text).json()["totals"]
    assert totals["read"] == 3 and totals["errors"] == 0


# ---------------------------------------------------------------- the one-step import

def test_the_one_step_import_writes_good_rows_and_reports_the_bad_ones(admin, security_db):
    name = f"Csvtest{admin['tag']}"
    text = HEADER + f"id-{name}-1,{name} One,C,TOR,25,1999-01-01,false,1000000\n" + f",{name} Bad,Q,TOR,25,,,\n# a comment,,,,,,,\n"
    body = _upload("/refresh/csv", admin, text, params={"note": "legacy"}).json()
    assert body["upserted"] == 1 and body["note"] == "legacy"
    assert len(body["errors"]) == 1 and body["errors"][0].startswith("Row 1:")
    assert security_db.players.find_one({"name": f"{name} One"})


# ---------------------------------------------------------------- bulk actions

@pytest.fixture
def three_players(admin, security_db):
    name = f"Csvtest{admin['tag']}"
    ids = [str(security_db.players.insert_one({"name": f"{name} {i}", "team": "TOR", "position": "C", "league": "ZZTEST", "is_prospect": False}).inserted_id)
           for i in range(3)]
    return {"name": name, "ids": ids}


def test_bulk_mark_and_unmark_prospect_by_ids_ignores_malformed_ids(admin, three_players, security_db):
    body = _post("/bulk", admin, json={"action": "mark_prospect", "player_ids": three_players["ids"][:2] + ["not-an-id"]}).json()
    assert body["affected"] == 2 and body["scope"]["player_ids_count"] == 3
    assert security_db.players.count_documents({"name": {"$regex": f"^{three_players['name']}"}, "is_prospect": True}) == 2
    assert _post("/bulk", admin, json={"action": "unmark_prospect", "player_ids": three_players["ids"]}).json()["affected"] == 2


def test_bulk_needs_a_scope_and_at_least_one_usable_id(admin):
    assert _post("/bulk", admin, json={"action": "delete"}).status_code == 400
    assert _post("/bulk", admin, json={"action": "delete", "player_ids": ["nope"]}).status_code == 400
    assert _post("/bulk", admin, json={"action": "explode", "player_ids": ["nope"]}).status_code == 422


def test_bulk_by_filter_can_mark_players_and_delete_never_removes_a_rostered_one(admin, three_players, security_db):
    flt = {"filter_q": three_players["name"], "filter_position": "C", "filter_league": "ZZTEST", "filter_is_prospect": False}
    assert _post("/bulk", admin, json={"action": "mark_prospect", **flt}).json()["affected"] == 3

    security_db.teams.insert_one({"name": "Bulk keeper", "league_id": "zz", "roster": [three_players["ids"][0]]})
    try:
        body = _post("/bulk", admin, json={"action": "delete", "filter_q": three_players["name"]}).json()
        assert body["affected"] == 2 and body["skipped_on_roster"] == 1
        assert body["scope"]["filter"] == {"q": three_players["name"]}
        assert security_db.players.find_one({"_id": ObjectId(three_players["ids"][0])}), "the rostered player stays"
    finally:
        security_db.teams.delete_many({"name": "Bulk keeper"})
