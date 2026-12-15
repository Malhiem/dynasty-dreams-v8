"""Public manager profiles (trophies, levels, private-league masking), profile edits and the 0-100 trust score."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

NOW = datetime.now(timezone.utc)


def call(method, path, who=None, **kw):
    return requests.request(method, f"{API_URL}/api{path}", headers=who["headers"] if who else {}, timeout=20, **kw)


@pytest.fixture
def made(security_db):
    leagues, teams = [], []
    def league(**fields):
        lid = str(security_db.leagues.insert_one({"name": f"Prof league {uuid.uuid4().hex[:6]}", "sport": "nhl", "format": "dynasty", **fields}).inserted_id)
        leagues.append(lid)
        return lid
    def team(league_id, owner, **fields):
        tid = str(security_db.teams.insert_one({"league_id": league_id, "owner_id": owner["id"], "name": fields.pop("name", "T"), "roster": [], "wins": 0, "losses": 0,
                                                "ties": 0, "points_for": 0.0, **fields}).inserted_id)
        teams.append(tid)
        return tid
    yield type("Made", (), {"league": staticmethod(league), "team": staticmethod(team)})
    security_db.leagues.delete_many({"_id": {"$in": [ObjectId(x) for x in leagues]}})
    security_db.teams.delete_many({"league_id": {"$in": leagues}})
    security_db.league_seasons.delete_many({"league_id": {"$in": leagues}})
    security_db.trades.delete_many({"league_id": {"$in": leagues}})


def test_a_profile_adds_up_records_trophies_and_level_and_hides_private_leagues(security_db, security_users, made):
    me, rival = security_users(), security_users()
    open_league = made.league(current_season_status="active")
    private_league = made.league(is_private=True, current_season_status="complete")
    old_league = made.league(current_season_status="complete")
    mine = made.team(open_league, me, name="Champs", wins=12, losses=3, ties=1, points_for=900.0, live_points=10.0, championship_won_at="2026-06-01",
                     division_winner_at="2026-04-01", conference_winner_at="2026-05-01", playoffs_reached_at="2026-04-20")
    made.team(open_league, rival, name="Rival", points_for=100.0)
    secret = made.team(private_league, me, name="Quiet", wins=1, playoff_runner_up_at="2025-06-01", consolation_won_at="2025-05-01")
    old = made.team(old_league, me, name="Old", wins=2)
    for year, order in ((2024, [old, "x", "y"]), (2023, ["x", old, "y"]), (2022, ["x", "y", old]), (2021, ["x", "y", "z", old])):
        security_db.league_seasons.insert_one({"league_id": old_league, "season_year": year,
                                               "teams": [{"team_id": t, "points_for": 100 - i} for i, t in enumerate(order)]})
    security_db.trades.insert_one({"league_id": open_league, "proposer_id": me["id"], "recipient_id": rival["id"], "status": "accepted"})
    security_db.trades.insert_one({"league_id": open_league, "proposer_id": rival["id"], "recipient_id": me["id"], "status": "pending"})
    security_db.drafts.insert_one({"league_id": open_league, "participants": [mine], "status": "complete"})
    security_db.waiver_claims.insert_one({"league_id": open_league, "team_id": mine, "status": "pending", "player_id": "p"})
    star = str(security_db.players.insert_one({"name": "Star", "position": "C", "team": "ZZZ", "live_stats": {"1": {"goals": 3, "assists": 2, "shots": 7}, "2": {"goals": 1}}}).inserted_id)
    keeper = str(security_db.players.insert_one({"name": "Keeper", "position": "G", "player_type": "goalie", "live_stats": {"1": {"wins": 1, "saves": 40}}}).inserted_id)
    security_db.teams.update_one({"_id": ObjectId(mine)}, {"$set": {"roster": [star, keeper]}})
    try:
        body = call("GET", f"/u/{me['username'].upper()}").json()
        stats = body["stats"]
        assert (stats["leagues_joined"], stats["total_wins"], stats["total_losses"], stats["total_ties"]) == (3, 15, 3, 1)
        assert (stats["championships_won"], stats["conference_titles"], stats["division_titles"], stats["consolations_won"], stats["runner_ups"],
                stats["playoff_appearances"], stats["regular_season_top3"]) == (1, 1, 1, 1, 1, 1, 3)
        assert (stats["trades_accepted"], stats["drafts_completed"], stats["waiver_claims"]) == (1, 1, 1)
        assert stats["total_points"] == 910.0
        kinds = {t["type"] for t in body["trophies"]}
        assert kinds == {"championship", "runner_up", "conference", "division", "consolation", "regular_season_first", "regular_season_second", "regular_season_third"}
        assert "Playoff Champion" in {t["label"] for t in body["trophies"]}
        # 150 (teams) + 300 (wins) + 25 + 40 + 5 + 182 (points) + 1075 (titles) = 1777 xp: levels cost 150, 200, ... so level 7 with 127 spare
        assert (body["level"], body["title"], body["xp_in_level"], body["xp_required_for_next"], body["progress_pct"]) == (7, "Rink Regular", 127, 450, 28.2)
        by_name = {t["team_name"]: t for t in body["teams"]}
        assert by_name["Champs"]["rank"] == 1 and by_name["Champs"]["total_teams"] == 2 and by_name["Champs"]["is_active"] is True
        assert by_name["Old"]["is_active"] is False
        assert by_name["Quiet"]["league_name"] == "Private League" and by_name["Quiet"]["league_id"] is None and by_name["Quiet"]["league_is_private"] is True
        assert {t["team_name"] for t in body["active_leagues"]} == {"Champs"}, "the two finished leagues are not active"
        dated = [t for t in body["trophies"] if t.get("earned_at")]
        assert body["trophies"][0].get("earned_at") == dated[0]["earned_at"], "trophies with a date come first, newest first"
        best = body["lifetime_top_performer"]
        assert best["name"] == "Star" and best["goals"] == 3 and best["is_goalie"] is False
        assert call("GET", "/u/nobody-" + uuid.uuid4().hex).status_code == 404
        loner = call("GET", f"/u/{rival['username']}").json()
        assert loner["lifetime_top_performer"] is None and loner["stats"]["leagues_joined"] == 1 and loner["trophies"] == []
    finally:
        security_db.players.delete_many({"_id": {"$in": [ObjectId(star), ObjectId(keeper)]}})
        security_db.drafts.delete_many({"participants": [mine]})
        security_db.waiver_claims.delete_many({"team_id": mine})


def test_profile_edits_change_only_what_was_sent_and_refuse_taken_names(security_users):
    me, other = security_users(), security_users()
    url = "/users/me/profile"
    assert call("PUT", url, None, json={"city": "Oslo"}).status_code == 401
    assert call("PUT", url, me, json={}).json()["updated"] is False
    done = call("PUT", url, me, json={"city": "Oslo", "country": "Norway", "favourite_team": "Leafs", "favourite_sport": "hockey", "province_state": "Oslo",
                                       "avatar_url": "https://example.com/a.png"}).json()
    assert done["updated"] is True and done["user"]["city"] == "Oslo" and done["user"]["country"] == "Norway"
    assert call("PUT", url, me, json={"city": "Oslo"}).json()["updated"] is False, "same value again changes nothing"
    cleared = call("PUT", url, me, json={"city": ""}).json()["user"]
    assert not cleared.get("city")
    assert call("PUT", url, me, json={"username": other["username"].upper()}).status_code == 409
    assert call("PUT", url, me, json={"email": other["email"].upper()}).status_code == 409
    renamed = call("PUT", url, me, json={"username": f"renamed_{uuid.uuid4().hex[:8]}", "email": f"new_{uuid.uuid4().hex[:8]}@example.com"}).json()
    assert renamed["updated"] is True and renamed["user"]["username"].startswith("renamed_")
    assert call("PUT", url, me, json={"avatar_url": "javascript:alert(1)"}).status_code == 422
    assert call("PUT", url, me, json={"username": "a"}).status_code == 422


def trust(security_users, security_db, **fields):
    user = security_users()
    if fields:
        security_db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": fields})
    return user


def test_trust_score_rewards_age_and_penalises_reports_flags_aliases_and_bans(security_db, security_users):
    admin, viewer = security_users(), security_users()
    security_db.users.update_one({"_id": ObjectId(admin["id"])}, {"$set": {"role": "admin"}})
    fetch = lambda target, who: call("GET", f"/users/{target['id']}/trust-score", who)
    assert call("GET", f"/users/{viewer['id']}/trust-score").status_code == 401
    assert call("GET", "/users/not-an-id/trust-score", viewer).status_code == 400
    assert call("GET", f"/users/{ObjectId()}/trust-score", viewer).status_code == 404

    veteran = trust(security_users, security_db, created_at=NOW - timedelta(days=3000))
    body = fetch(veteran, viewer).json()
    assert body["score"] == 100 and body["tier"] == "trusted" and "breakdown" not in body, "members see the tier, not the reasons"
    detail = fetch(veteran, admin).json()["breakdown"]
    assert detail["account_age_bonus"] == 30 and detail["chargeback_flags"] == 0 and detail["status"] == "active"

    text_dated = trust(security_users, security_db, created_at=(NOW - timedelta(days=240)).isoformat().replace("+00:00", "Z"))
    assert fetch(text_dated, admin).json()["breakdown"]["account_age_bonus"] == 10
    naive = trust(security_users, security_db, created_at=datetime.utcnow() - timedelta(days=48))
    assert fetch(naive, admin).json()["breakdown"]["account_age_bonus"] == 2
    broken = trust(security_users, security_db, created_at=12345)
    assert fetch(broken, admin).json()["score"] == 70

    troubled = trust(security_users, security_db, created_at=NOW, chargeback_flags=[{"at": "x"}])
    security_db.user_reports.insert_many([{"target_user_id": troubled["id"], "status": "resolved", "resolution_action": a} for a in ("warning", "ban", "dismiss")])
    security_db.moderation_queue.insert_many([{"author_id": troubled["id"], "status": s} for s in ("pending", "deleted", "approved")])
    ip, device = f"203.0.113.{uuid.uuid4().int % 250}", uuid.uuid4().hex
    friend = security_users()
    security_db.user_login_audit.insert_many([{"user_id": troubled["id"], "ip": ip, "device_hash": device}, {"user_id": friend["id"], "ip": ip, "device_hash": device}])
    try:
        scored = fetch(troubled, admin).json()
        assert scored["breakdown"]["reports_resolved_against"] == 2 and scored["breakdown"]["mod_queue_hits"] == 2
        assert (scored["breakdown"]["ip_aliases"], scored["breakdown"]["device_aliases"]) == (1, 1)
        assert scored["score"] == 0 and scored["tier"] == "risky", "70 - 20 - 10 - 30 - 25 is below zero, so the score stops at 0"
        suspended = trust(security_users, security_db, created_at=NOW, status="suspended")
        assert (fetch(suspended, admin).json()["score"], fetch(suspended, admin).json()["tier"]) == (30, "watch")
        security_db.users.update_one({"_id": ObjectId(troubled["id"])}, {"$set": {"status": "banned"}})
        banned = fetch(troubled, admin).json()
        assert banned["score"] == 0 and banned["tier"] == "risky"
        neutral = trust(security_users, security_db, created_at=NOW, chargeback_flags=[{"a": 1}])
        assert fetch(neutral, admin).json()["tier"] == "neutral" and fetch(neutral, admin).json()["score"] == 45
    finally:
        security_db.user_login_audit.delete_many({"user_id": {"$in": [troubled["id"], friend["id"]]}})
        security_db.user_reports.delete_many({"target_user_id": troubled["id"]})
        security_db.moderation_queue.delete_many({"author_id": troubled["id"]})
