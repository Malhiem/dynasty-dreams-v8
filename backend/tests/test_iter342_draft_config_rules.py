"""Keeper and expansion draft settings: who may change them, what is rejected, and the protection-list ribbon."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def call(method, path, who=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=who["headers"] if who else {}, timeout=20, **kw)


@pytest.fixture
def cfg(private_team, security_db, security_users):
    db = security_db
    db.teams.delete_many({"league_id": private_team["league_id"], "_id": {"$ne": ObjectId(private_team["id"])}})
    base = f"/leagues/{private_team['league_id']}"
    yield {"db": db, "base": base, "league_id": private_team["league_id"], "owner": private_team["owner"], "team": private_team["id"], "other": security_users()}


def league_set(c, **fields):
    c["db"].leagues.update_one({"_id": ObjectId(c["league_id"])}, {"$set": fields})


# ---------------------------------------------------------------- keeper and expansion settings

@pytest.mark.parametrize("bad", [
    {"cost_method": "free"}, {"num_keepers": "three"}, {"num_keepers": -1}, {"enabled": "yes"}, {"allow_rookie_exception": 1},
])
def test_keeper_settings_reject_bad_values_and_good_ones_are_saved(cfg, bad):
    url = f"{cfg['base']}/keeper-config"
    assert call("PUT", url, cfg["owner"], json={"config": bad}).status_code == 400
    good = {"enabled": True, "num_keepers": 3, "cost_method": "previous_round_drafted", "declaration_deadline_days": 7, "allow_rookie_exception": False}
    assert call("PUT", url, cfg["owner"], json={"config": good}).json()["config"] == good
    assert call("GET", url, cfg["owner"]).json()["config"] == good
    assert call("GET", url).status_code == 401


def test_only_commissioners_change_draft_settings_and_unknown_leagues_are_not_found(cfg):
    for method, path, body in (("PUT", "keeper-config", {"config": {}}), ("PUT", "expansion-config", {"config": {}}),
                               ("PUT", "next-draft-type", {"draft_type": "keeper"}), ("PUT", "first-draft-completed", {"completed": True})):
        assert call(method, f"{cfg['base']}/{path}", None, json=body).status_code == 401
        assert call(method, f"{cfg['base']}/{path}", cfg["other"], json=body).status_code == 403, path
        missing = call(method, f"/leagues/{ObjectId()}/{path}", cfg["owner"], json=body)
        assert missing.status_code == 404, path
    assert call("GET", f"/leagues/{ObjectId()}/keeper-config", cfg["owner"]).status_code == 404
    assert call("GET", f"/leagues/{ObjectId()}/expansion-config", cfg["owner"]).status_code == 404
    assert call("GET", "/leagues/not-an-id/expansion-config", cfg["owner"]).status_code == 400


@pytest.mark.parametrize("bad", [
    {"protection": {"list_visibility": "friends"}}, {"compensation_pick": {"applies_to": "never"}}, {"compensation_pick": {"threshold_type": "age"}},
    {"pick_order": {"method": "dice"}}, {"pick_order": {"style": "spiral"}}, {"protection": {"max_taken_per_roster": 9}},
    {"expansion_picks": [{"placement": "middle"}]}, {"expansion_picks": [{"round": 0}]}, {"expansion_picks": [{"placement": "lottery_odds"}]},
])
def test_expansion_settings_reject_bad_values(cfg, bad):
    assert call("PUT", f"{cfg['base']}/expansion-config", cfg["owner"], json={"config": bad}).status_code == 400


def test_valid_expansion_settings_are_saved(cfg):
    good = {"enabled": True, "protection": {"list_visibility": "public", "reveal_days_before": 3, "max_protected": 2, "max_taken_per_roster": 1},
            "compensation_pick": {"applies_to": "threshold", "threshold_type": "aav"}, "pick_order": {"method": "automatic", "style": "snake"},
            "expansion_picks": [{"placement": "lottery_odds", "round": 1, "lottery_odds": [50, 30, 20]}, {"placement": "top", "round": 2}]}
    assert call("PUT", f"{cfg['base']}/expansion-config", cfg["owner"], json={"config": good}).status_code == 200
    assert call("GET", f"{cfg['base']}/expansion-config", cfg["owner"]).json()["config"] == good


def test_the_next_draft_type_is_limited_to_known_types_and_start_up_only_once(cfg):
    url = f"{cfg['base']}/next-draft-type"
    assert call("PUT", url, cfg["owner"], json={"draft_type": "lottery"}).status_code == 400
    assert call("PUT", url, cfg["owner"], json={"draft_type": " keeper "}).json()["next_draft_type"] == "keeper"
    assert call("PUT", url, cfg["owner"], json={"draft_type": ""}).json()["next_draft_type"] is None
    assert call("PUT", url, cfg["owner"], json={"draft_type": "startup"}).status_code == 200
    assert call("PUT", f"{cfg['base']}/first-draft-completed", cfg["owner"], json={"completed": True}).json()["first_draft_completed"] is True
    assert call("PUT", url, cfg["owner"], json={"draft_type": "startup"}).status_code == 400, "the first draft is done: choose a redraft"
    assert call("PUT", url, cfg["owner"], json={"draft_type": "redraft"}).status_code == 200


# ---------------------------------------------------------------- the protection-list ribbon

def test_the_ribbon_reports_the_keeper_declaration_deadline_and_whether_my_team_has_filed(cfg):
    url = f"{cfg['base']}/protection-list/status"
    assert call("GET", f"/leagues/{ObjectId()}/protection-list/status", cfg["owner"]).status_code == 404
    assert call("GET", "/leagues/nonsense/protection-list/status", cfg["owner"]).status_code == 400
    assert call("GET", url, None).status_code == 401
    assert call("GET", url, cfg["owner"]).json()["applicable"] is False, "no draft type configured"

    draft_day = datetime(2027, 9, 20, 18, 0, tzinfo=timezone.utc)
    league_set(cfg, draft_order_scheduled_at=draft_day.isoformat().replace("+00:00", "Z"), keeper_config={"enabled": True, "declaration_deadline_days": 5})
    keeper = call("GET", url, cfg["owner"]).json()
    assert keeper["applicable"] is True and keeper["draft_type"] == "keeper" and keeper["my_team_id"] == cfg["team"] and keeper["submitted"] is False
    assert datetime.fromisoformat(keeper["deadline_at"]) == draft_day - timedelta(days=5)
    cfg["db"].protection_lists.insert_one({"league_id": cfg["league_id"], "team_id": cfg["team"], "draft_type": "keeper", "protected_player_ids": []})
    assert call("GET", url, cfg["owner"]).json()["submitted"] is True
    assert call("GET", url, cfg["other"]).status_code == 403, "only the league's members see its ribbon"

    league_set(cfg, keeper_config={"enabled": True, "declaration_deadline_days": 0})
    assert call("GET", url, cfg["owner"]).json()["applicable"] is False, "no days before the draft, no deadline"
    league_set(cfg, draft_order_scheduled_at="not a date", keeper_config={"enabled": True, "declaration_deadline_days": 5})
    assert call("GET", url, cfg["owner"]).json()["deadline_at"] is None

    league_set(cfg, draft_order_scheduled_at=draft_day, next_draft_type="expansion",
               expansion_config={"enabled": True, "protection": {"list_visibility": "public", "reveal_days_before": 2}})
    stored_without_zone = datetime.fromisoformat(call("GET", url, cfg["owner"]).json()["deadline_at"]).replace(tzinfo=None)
    assert stored_without_zone == (draft_day - timedelta(days=2)).replace(tzinfo=None), "a date saved as a datetime comes back without a zone"
    league_set(cfg, expansion_config={"enabled": True, "protection": {"list_visibility": "secret"}})
    assert call("GET", url, cfg["owner"]).json()["deadline_at"].startswith("2027-09-20T18:00"), "a secret list closes when the draft starts"
    league_set(cfg, expansion_config={"enabled": True, "protection": {"list_visibility": "public", "reveal_days_before": "soon"}})
    assert call("GET", url, cfg["owner"]).json()["deadline_at"] is None


def test_the_draft_type_falls_back_to_whichever_format_is_switched_on(cfg):
    url = f"{cfg['base']}/protection-list/status"
    league_set(cfg, draft_order_scheduled_at="2027-09-20T18:00:00+00:00", expansion_config={"enabled": True})
    assert call("GET", url, cfg["owner"]).json()["draft_type"] == "expansion"
    league_set(cfg, expansion_config={"enabled": False}, keeper_config={"enabled": True, "declaration_deadline_days": 1})
    assert call("GET", url, cfg["owner"]).json()["draft_type"] == "keeper"


# ---------------------------------------------------------------- protecting players

def test_owners_protect_players_within_the_limit_and_commissioners_can_protect_for_inactive_teams(cfg):
    db, league_id, team = cfg["db"], cfg["league_id"], cfg["team"]
    base = f"{cfg['base']}/protection-list"
    league_set(cfg, expansion_config={"enabled": True, "protection": {"max_protected": 2}}, keeper_config={"enabled": True, "num_keepers": 1})
    toggle = lambda who, player, **body: call("POST", f"{base}/{team}/toggle", who, json={"player_id": player, **body})
    assert toggle(cfg["other"], "p1").status_code == 403
    assert call("POST", f"/leagues/{league_id}/protection-list/{ObjectId()}/toggle", cfg["owner"], json={"player_id": "p1"}).status_code == 404
    assert call("POST", f"/leagues/{ObjectId()}/protection-list/{team}/toggle", cfg["owner"], json={"player_id": "p1"}).status_code == 404
    foreign = str(db.teams.insert_one({"league_id": "someone-elses", "owner_id": cfg["owner"]["id"], "name": "Elsewhere", "roster": []}).inserted_id)
    assert call("POST", f"/leagues/{league_id}/protection-list/{foreign}/toggle", cfg["owner"], json={"player_id": "p1"}).status_code == 404
    assert toggle(cfg["owner"], "p1", draft_type="trade").status_code == 400

    assert toggle(cfg["owner"], "p1").json() == {"ok": True, "action": "added", "protected_player_ids": ["p1"], "count": 1}
    assert toggle(cfg["owner"], "p2").json()["count"] == 2
    over = toggle(cfg["owner"], "p3")
    assert over.status_code == 400 and "more than 2" in over.text
    assert toggle(cfg["owner"], "p1").json()["action"] == "removed"
    assert call("GET", f"{base}/{team}", cfg["owner"]).json() == {"league_id": league_id, "team_id": team, "draft_type": "expansion", "submitted": True, "protected_player_ids": ["p2"]}
    assert call("GET", f"{base}/{team}", cfg["owner"], params={"draft_type": "keeper"}).json()["submitted"] is False

    assert toggle(cfg["owner"], "k1", draft_type="keeper").json()["count"] == 1
    too_many = toggle(cfg["owner"], "k2", draft_type="keeper")
    assert too_many.status_code == 400 and "more than 1" in too_many.text
    db.protection_lists.delete_many({"league_id": league_id})
    db.teams.delete_one({"_id": ObjectId(foreign)})


def test_a_commissioner_can_auto_protect_a_teams_best_paid_players(cfg):
    db, league_id, team = cfg["db"], cfg["league_id"], cfg["team"]
    url = f"{cfg['base']}/protection-list/auto-protect"
    call_it = lambda who, **body: call("POST", url, who, json={"team_id": team, **body})
    assert call_it(cfg["other"]).status_code == 403
    assert call("POST", url, cfg["owner"], json={"team_id": str(ObjectId())}).status_code == 404
    assert call_it(cfg["owner"]).status_code == 400, "no protection slots configured"
    league_set(cfg, expansion_config={"enabled": True, "protection": {"max_protected": 2}})
    ids = {n: str(db.players.insert_one({"name": n, "league_id": league_id, "team_id": team, "contract": {"salary": s}, "stats": {"fppg": f}}).inserted_id)
           for n, s, f in (("cheap", 1, 9.0), ("mid", 5, 1.0), ("rich", 9, 2.0))}
    try:
        by_salary = call_it(cfg["owner"]).json()
        assert by_salary["protected_player_ids"] == [ids["rich"], ids["mid"]] and by_salary["metric"] == "salary"
        by_points = call_it(cfg["owner"], metric="FPPG").json()
        assert by_points["protected_player_ids"] == [ids["cheap"], ids["rich"]] and by_points["metric"] == "fppg"
        doc = db.protection_lists.find_one({"league_id": league_id, "team_id": team, "draft_type": "expansion"})
        assert doc["auto_protected_metric"] == "fppg" and doc["auto_protected_by"] == cfg["owner"]["id"]
        board = call("GET", f"{cfg['base']}/expansion-draft-board", cfg["owner"]).json()["teams"]
        mine = next(t for t in board if t["team_id"] == team)
        assert mine["submitted"] is True and {p["name"] for p in mine["protected"]} == {"cheap", "rich"} and [p["name"] for p in mine["unprotected"]] == ["mid"]
        assert call("GET", f"{cfg['base']}/expansion-draft-board", cfg["other"]).status_code == 403
        assert call("GET", f"/leagues/{ObjectId()}/expansion-draft-board", cfg["owner"]).status_code in (403, 404)
    finally:
        db.players.delete_many({"league_id": league_id})
        db.protection_lists.delete_many({"league_id": league_id})


def test_the_system_lottery_date_is_for_platform_admins_only(cfg):
    db = cfg["db"]
    url = "/admin/draft-lottery-date"
    previous = db.system_settings.find_one({"_id": "draft_lottery"})
    assert call("GET", url, cfg["owner"]).status_code == 403 and call("PUT", url, cfg["owner"], json={"nhl_lottery_date": "2027-05-01"}).status_code == 403
    db.users.update_one({"_id": ObjectId(cfg["owner"]["id"])}, {"$set": {"role": "admin"}})
    try:
        assert call("PUT", url, cfg["owner"], json={"nhl_lottery_date": " 2027-05-01 "}).json()["nhl_lottery_date"] == "2027-05-01"
        assert call("GET", url, cfg["owner"]).json() == {"nhl_lottery_date": "2027-05-01"}
        assert call("PUT", url, cfg["owner"], json={"nhl_lottery_date": "  "}).json()["nhl_lottery_date"] is None
        db.system_settings.update_one({"_id": "draft_lottery"}, {"$set": {"nhl_lottery_date": datetime(2027, 5, 2, tzinfo=timezone.utc)}})
        assert call("GET", url, cfg["owner"]).json()["nhl_lottery_date"].startswith("2027-05-02")
    finally:
        db.system_settings.delete_one({"_id": "draft_lottery"})
        if previous:
            db.system_settings.insert_one(previous)
