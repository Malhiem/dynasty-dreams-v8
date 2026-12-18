"""Commissioner edits to league settings: playoff-window sanity checks, the rule-change notice to every manager but the editor, and the audit trail."""
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def put(headers, league, **body):
    return requests.put(f"{API_URL}/api/leagues/{league}", headers=headers, json=body, timeout=20)


def test_playoff_windows_are_checked_for_order_length_and_consolation_size(private_team, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]["headers"]
    security_db.leagues.update_one({"_id": ObjectId(league)}, {"$set": {"max_teams": 8, "current_teams": 8}})
    ends_early = put(commissioner, league, regular_season_weeks=18, playoff_start_week=19, playoff_end_week=17)
    assert ends_early.status_code == 400 and "cannot be before playoff start week (19)" in ends_early.json()["detail"]
    one_round_one_week = put(commissioner, league, regular_season_weeks=18, playoff_start_week=19, playoff_end_week=19, playoff_rounds=2, playoff_teams=4)
    assert one_round_one_week.status_code == 400 and "2 rounds need at least 2 weeks, but only 1 week configured" in one_round_one_week.json()["detail"]
    single = put(commissioner, league, regular_season_weeks=18, playoff_start_week=19, playoff_end_week=19, playoff_rounds=1, playoff_teams=2)
    assert single.status_code == 200, single.text
    too_many = put(commissioner, league, consolation_teams=7)
    assert too_many.status_code == 400 and "at most 6 teams" in too_many.json()["detail"], "8 teams minus 2 in the playoffs"
    assert put(commissioner, league, consolation_teams=6).status_code == 200
    off = put(commissioner, league, playoffs_enabled=False, playoff_start_week=3)
    assert off.status_code == 200, "no playoff checks while playoffs are switched off"
    assert security_db.leagues.find_one({"_id": ObjectId(league)})["playoff_start_week"] == 3


def test_a_settings_change_notifies_owners_and_co_owners_but_not_the_editor_and_is_audited(private_team, security_users, security_db):
    league, commissioner = private_team["league_id"], private_team["owner"]
    manager, co_owner = security_users(), security_users()
    team = security_db.teams.insert_one({"league_id": league, "name": "Notified", "owner_id": manager["id"], "co_owner_ids": [co_owner["id"], ""], "roster": []}).inserted_id
    try:
        changed = put(commissioner["headers"], league, regular_season_weeks=22, playoffs_enabled=False)
        assert changed.status_code == 200, changed.text
        for person in (manager, co_owner):
            notice = security_db.notifications.find_one({"user_id": person["id"], "league_id": league})
            assert notice["title"] == "League rule changed" and "updated:" in notice["message"] and notice["link"] == f"/leagues/{league}"
        assert security_db.notifications.count_documents({"user_id": commissioner["id"], "league_id": league, "title": "League rule changed"}) == 0, "the editor is not pinged"
        audit = security_db.audit_log.find_one({"league_id": league, "action": "league_settings_updated"})
        assert audit["role"] == "commissioner" and audit["diff"]["regular_season_weeks"]["to"] == 22
        before = security_db.notifications.count_documents({"league_id": league})
        assert put(commissioner["headers"], league, regular_season_weeks=22).status_code == 200
        assert security_db.notifications.count_documents({"league_id": league}) == before, "saving the same values changes nothing and notifies no one"
        assert put(manager["headers"], league, regular_season_weeks=10).status_code == 403
    finally:
        security_db.teams.delete_one({"_id": team})
        security_db.notifications.delete_many({"league_id": league})
        security_db.audit_log.delete_many({"league_id": league})
