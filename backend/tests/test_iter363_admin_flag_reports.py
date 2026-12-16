"""The platform admin's moderation reports: pairs who trade lopsidedly, teams that bench their stars late in the season, lineup audit trail."""
import os
import uuid
from datetime import datetime, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture(scope="module")
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def get(admin, path, **params):
    return requests.get(f"{API_URL}/api/admin/platform/{path}", headers=admin, params=params, timeout=30)


def test_a_pair_who_keep_trading_one_sidedly_is_flagged_with_who_benefits(admin, security_db, security_users):
    low, high = security_users(), security_users()
    star = str(security_db.players.insert_one({"name": "Collusion Star", "position": "C", "points": 100, "age": 25, "salary": 10_000_000}).inserted_id)
    scrub = str(security_db.players.insert_one({"name": "Collusion Scrub", "position": "C", "points": 10, "age": 35, "salary": 1_000_000}).inserted_id)
    league = "collusion-" + uuid.uuid4().hex[:6]
    ids = []
    for _ in range(3):
        ids.append(security_db.trades.insert_one({"league_id": league, "status": "executed", "submitted_at": now_iso(), "proposer_id": low["id"], "target_owner_id": high["id"],
                                                  "assets_offered": [{"asset_type": "player", "player_id": star}],
                                                  "assets_requested": [{"asset_type": "player", "player_id": scrub}]}).inserted_id)
    ids.append(security_db.trades.insert_one({"league_id": league, "status": "executed", "submitted_at": now_iso(), "proposer_id": low["id"], "assets_offered": [], "assets_requested": []}).inserted_id)
    try:
        body = get(admin, "collusion-flags", min_trades=3, min_net_favor_pct=10).json()
        pair = next(p for p in body["pairs"] if set(p["pair"]) == {low["id"], high["id"]})
        assert pair["trade_count"] == 3 and abs(pair["net_favor"]) >= 10 and len(pair["trades"]) == 3
        assert pair["favored_user_id"] in pair["pair"] and set(pair["users"]) == {low["id"], high["id"]}
        assert all(t["favored_side"] == "requested" for t in pair["trades"]), "the team that received the star got the better side"
        assert pair["favored_user_id"] == high["id"], "the manager who received the star, not the one who gave it away, is the one favored"
        assert [p["net_favor"] for p in body["pairs"]] == sorted((p["net_favor"] for p in body["pairs"]), key=abs, reverse=True)
        assert not [p for p in get(admin, "collusion-flags", min_trades=4, min_net_favor_pct=10).json()["pairs"] if set(p["pair"]) == {low["id"], high["id"]}]
        assert get(admin, "collusion-flags", min_trades=1).status_code == 422
    finally:
        security_db.trades.delete_many({"_id": {"$in": ids}})
        security_db.players.delete_many({"_id": {"$in": [ObjectId(star), ObjectId(scrub)]}})


def test_a_team_outside_the_playoffs_that_benches_its_best_paid_players_late_in_the_season_is_flagged(admin, security_db, security_users):
    owner = security_users()
    league = str(security_db.leagues.insert_one({"name": "Tank Watch", "playoff_teams": 1, "current_week": 9, "regular_season_weeks": 10, "commissioner_id": owner["id"]}).inserted_id)
    early = str(security_db.leagues.insert_one({"name": "Early Season", "playoff_teams": 1, "current_week": 2, "regular_season_weeks": 10}).inserted_id)
    stars = [f"star-{i}" for i in range(6)]
    salaries = {pid: 9_000_000 - i * 1_000_000 for i, pid in enumerate(stars)}
    leader = str(security_db.teams.insert_one({"league_id": league, "name": "Leader", "wins": 8, "points_for": 900, "player_salaries": salaries}).inserted_id)
    tanker = str(security_db.teams.insert_one({"league_id": league, "name": "Tanker", "owner_id": owner["id"], "owner_name": "T. Anker", "wins": 1, "points_for": 400, "player_salaries": salaries}).inserted_id)
    quiet = str(security_db.teams.insert_one({"league_id": league, "name": "Quiet", "wins": 0, "points_for": 300, "player_salaries": salaries}).inserted_id)
    nothing = str(security_db.teams.insert_one({"league_id": league, "name": "NoSalaries", "wins": 0, "points_for": 100}).inserted_id)
    security_db.teams.insert_one({"league_id": early, "name": "TooEarly", "wins": 0, "player_salaries": salaries})
    for team, benched in ((tanker, [stars[0], stars[1], stars[2], "bench-warmer"]), (quiet, [stars[0]]), (nothing, stars[:3])):
        security_db.activity_feed.insert_one({"league_id": league, "event_type": "lineup_set", "created_at": now_iso(), "metadata": {"team_id": team, "benched_player_ids": benched}})
    try:
        flagged = get(admin, "tanking-flags").json()["flagged"]
        mine = next(f for f in flagged if f["league_id"] == league)
        assert mine["league_name"] == "Tank Watch" and mine["weeks_left"] == 1
        assert [t["team_name"] for t in mine["teams"]] == ["Tanker"], "only the team that benched two or more of its top five, and is outside the cut"
        assert mine["teams"][0]["benched_top5_count"] == 3 and mine["teams"][0]["owner_id"] == owner["id"] and len(mine["teams"][0]["evidence"]) == 3
        assert early not in {f["league_id"] for f in flagged}
        assert get(admin, "tanking-flags", weeks_window=11).status_code == 422
    finally:
        security_db.leagues.delete_many({"_id": {"$in": [ObjectId(league), ObjectId(early)]}})
        security_db.teams.delete_many({"league_id": {"$in": [league, early]}})
        security_db.activity_feed.delete_many({"league_id": league})


def test_the_lineup_audit_lists_changes_with_who_made_them_and_flags_one_address_used_by_two_accounts(admin, security_db, security_users):
    first, second = security_users(), security_users()
    league = str(security_db.leagues.insert_one({"name": "Audit League"}).inserted_id)
    team = str(ObjectId())
    ip = "203.0.113." + str(uuid.uuid4().int % 200 + 10)
    for who in (first, second):
        security_db.activity_feed.insert_one({"league_id": league, "event_type": "lineup_set", "user_id": who["id"], "message": "Lineup updated", "created_at": now_iso(),
                                              "metadata": {"team_id": team, "ip": ip, "user_agent": "pytest", "device_fingerprint": f"{ip}::pytest", "summary": "Moved a star"}})
    security_db.activity_feed.insert_one({"league_id": league, "event_type": "lineup_set", "user_id": "not-an-object-id", "created_at": now_iso(), "metadata": {"team_id": team, "ip": "198.51.100.9"}})
    try:
        body = get(admin, "lineup-audit", league_id=league).json()
        assert len(body["entries"]) == 3 and {e["league_name"] for e in body["entries"]} == {"Audit League"}
        known = [e for e in body["entries"] if e["user"]]
        assert len(known) == 2 and known[0]["ip"] == ip and known[0]["summary"] in ("Moved a star", "Lineup updated")
        flag = next(f for f in body["multi_account_flags"] if f["ip"] == ip)
        assert flag["user_count"] == 2 and len(flag["users"]) == 2
        assert len(get(admin, "lineup-audit", league_id=league, user_id=first["id"]).json()["entries"]) == 1
        assert len(get(admin, "lineup-audit", team_id=team, limit=2).json()["entries"]) == 2
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(league)})
        security_db.activity_feed.delete_many({"league_id": league})
