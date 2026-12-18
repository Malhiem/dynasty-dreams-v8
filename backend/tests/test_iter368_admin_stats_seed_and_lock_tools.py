"""Platform-admin tools: stats pipeline warnings and status, league search, scoring-roster locking, and the trade/draft-pick QA seeding helpers."""
import os
import uuid
from datetime import datetime, timezone

import pytest
import requests
from bson import ObjectId

from routes.admin import stats_warnings
from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}


@pytest.fixture(scope="module")
def admin():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def call(method, headers, path, **kwargs):
    return requests.request(method, f"{API_URL}/api/admin/{path}", headers=headers, timeout=30, **kwargs)


def league_with_teams(db, count, **fields):
    """A league whose teams each hold two real players."""
    league = str(db.leagues.insert_one({"name": "Seed Lab " + uuid.uuid4().hex[:6], "current_week": 3, **fields}).inserted_id)
    teams, players = [], []
    for i in range(count):
        roster = [str(db.players.insert_one({"name": f"Seed {league[-4:]}-{i}-{n}", "position": "C", "nhl_team": "EDM"}).inserted_id) for n in range(2)]
        players += roster
        teams.append(str(db.teams.insert_one({"league_id": league, "name": f"Team {'ABCDEF'[i]}", "owner_id": f"owner-{i}", "roster": roster}).inserted_id))
    return league, teams, players


def clean(db, league, teams, players):
    db.trades.delete_many({"league_id": league})
    db.draft_picks.delete_many({"league_id": league})
    db.scoring_rosters.delete_many({"league_id": league})
    db.teams.delete_many({"league_id": league})
    db.leagues.delete_one({"_id": ObjectId(league)})
    db.players.delete_many({"_id": {"$in": [ObjectId(p) for p in players]}})


def test_the_stats_pipeline_warns_about_failures_staleness_and_a_game_catchup_that_fell_behind():
    in_season = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    fresh = {"latest": {"ok": True, "ran_at": "2026-12-15T06:00:00+00:00"}}
    assert stats_warnings(fresh, {"through": "2026-12-14"}, 0, now=in_season) == []
    failed = {"latest": {"ok": False, "error": "timeout", "ran_at": "2026-12-15T06:00:00+00:00", "missing_fields": ["hits", "blocks"]}}
    assert stats_warnings(failed, {}, 0, now=in_season) == ["Last season-totals refresh failed: timeout", "NHL report fields not found (renamed?): hits, blocks"]
    assert stats_warnings({"latest": {"ok": True, "ran_at": "2026-12-12T06:00:00+00:00"}}, {}, 0, now=in_season) == ["Season totals have not refreshed in over 36 hours"]
    assert stats_warnings({}, {}, 0, now=in_season) == ["Season totals have never refreshed"]
    assert stats_warnings({"latest": {"ok": True, "ran_at": "garbage"}}, {}, 0, now=in_season) == ["Season totals have never refreshed"]
    assert stats_warnings(fresh, {"through": "2026-12-01"}, 0, now=in_season) == ["Game catch-up is behind: processed through 2026-12-01"]
    assert stats_warnings(fresh, {"through": "not-a-date"}, 2, now=in_season) == ["2 game(s) could not be fetched after repeated tries"]
    summer = datetime(2026, 8, 1, tzinfo=timezone.utc)
    assert stats_warnings({}, {"through": "2026-05-01"}, 0, now=summer) == [], "nothing is stale in the off-season"


def test_the_stats_status_report_combines_refresh_state_catchup_progress_and_failed_games(admin, security_db):
    saved = {key: security_db.system_state.find_one({"_id": key}) for key in ("season_totals", "game_catchup")}
    marker = "status-" + uuid.uuid4().hex[:6]
    security_db.processed_games.insert_one({"game_id": marker, "state": "failed"})
    try:
        security_db.system_state.replace_one({"_id": "season_totals"}, {"_id": "season_totals", "latest": {"ok": False, "error": "NHL down", "ran_at": datetime.now(timezone.utc).isoformat()}}, upsert=True)
        security_db.system_state.replace_one({"_id": "game_catchup"}, {"_id": "game_catchup", "through": "2020-01-01", "latest": {"games": 3}}, upsert=True)
        body = call("GET", admin, "stats-status").json()
        assert body["season_totals"]["error"] == "NHL down"
        assert body["game_catchup"]["through"] == "2020-01-01" and body["game_catchup"]["latest"] == {"games": 3} and body["game_catchup"]["failed_games"] >= 1
        assert "Last season-totals refresh failed: NHL down" in body["warnings"]
    finally:
        security_db.processed_games.delete_many({"game_id": marker})
        for key, doc in saved.items():
            security_db.system_state.delete_one({"_id": key})
            if doc:
                security_db.system_state.insert_one(doc)


def test_ordinary_users_cannot_use_any_of_these_admin_tools(security_users):
    user = security_users()
    league = str(ObjectId())
    attempts = [("GET", "stats-status", {}), ("GET", "leagues/search", {"params": {"q": "anything"}}), ("POST", "lock-scoring-rosters", {"json": {"league_id": league}}),
                ("POST", "trades/clear", {"params": {"league_id": league}}), ("POST", "seed/draft-picks", {"params": {"league_id": league}}),
                ("POST", "seed/trade-scenarios", {"params": {"league_id": league}}), ("POST", "seed/pending-trade", {"json": {"league_id": league}})]
    assert [call(m, user["headers"], p, **kw).status_code for m, p, kw in attempts] == [403] * len(attempts)


def test_league_search_finds_leagues_by_name_fragment_or_exact_id(admin, security_db):
    token = uuid.uuid4().hex[:8]
    league = str(security_db.leagues.insert_one({"name": f"Findable {token} League", "season": "2026-2027", "scoring_format": "points"}).inserted_id)
    try:
        assert call("GET", admin, "leagues/search", params={"q": "x"}).json() == {"leagues": []}, "one letter is too short to search"
        by_name = call("GET", admin, "leagues/search", params={"q": token.upper()}).json()["leagues"]
        assert by_name == [{"id": league, "name": f"Findable {token} League", "season": "2026-2027", "scoring_format": "points"}]
        assert [row["id"] for row in call("GET", admin, "leagues/search", params={"q": league}).json()["leagues"]] == [league]
        assert call("GET", admin, "leagues/search", params={"q": "(" + token}).json()["leagues"] == [], "regex characters are matched literally"
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(league)})


def test_locking_scoring_rosters_snapshots_each_team_once_and_rejects_missing_leagues(admin, security_db):
    league, teams, players = league_with_teams(security_db, 3, current_week=4)
    try:
        assert call("POST", admin, "lock-scoring-rosters", json={}).status_code == 400
        assert call("POST", admin, "lock-scoring-rosters", json={"league_id": str(ObjectId())}).status_code == 404
        first = call("POST", admin, "lock-scoring-rosters", json={"league_id": league}).json()
        assert first == {"league_id": league, "week": 4, "snapshots_created": 3}
        assert call("POST", admin, "lock-scoring-rosters", json={"league_id": league}).json()["snapshots_created"] == 0
        other = call("POST", admin, "lock-scoring-rosters", json={"league_id": league, "week": 6}).json()
        assert other["week"] == 6 and other["snapshots_created"] == 3
        assert security_db.scoring_rosters.count_documents({"league_id": league}) == 6
    finally:
        clean(security_db, league, teams, players)


def test_draft_picks_can_be_seeded_repeatedly_and_trade_clearing_returns_every_pick_to_its_original_team(admin, security_db):
    league, teams, players = league_with_teams(security_db, 3)
    empty_league = str(security_db.leagues.insert_one({"name": "No Teams"}).inserted_id)
    try:
        assert call("POST", admin, "seed/draft-picks", params={"league_id": str(ObjectId())}).status_code == 404
        assert call("POST", admin, "seed/draft-picks", params={"league_id": empty_league}).status_code == 400
        assert call("POST", admin, "seed/draft-picks", params={"league_id": league, "rounds": 11}).status_code == 422
        first = call("POST", admin, "seed/draft-picks", params={"league_id": league, "year": 2027, "rounds": 2}).json()
        assert (first["teams"], first["inserted"], first["skipped"]) == (3, 6, 0)
        assert call("POST", admin, "seed/draft-picks", params={"league_id": league, "year": 2027, "rounds": 3}).json()["inserted"] == 3, "only the new round is added"
        pick = security_db.draft_picks.find_one({"league_id": league, "round": 2, "original_team_id": teams[1]})
        assert pick["overall"] == 5 and pick["original_team_name"] == "Team B" and pick["current_team_id"] == teams[1]

        security_db.draft_picks.update_one({"_id": pick["_id"]}, {"$set": {"current_team_id": teams[0], "current_team_name": "Team A", "trade_history": [{"to": teams[0]}]}})
        security_db.trades.insert_many([{"league_id": league, "status": "pending"}, {"league_id": league, "status": "executed"}])
        cleared = call("POST", admin, "trades/clear", params={"league_id": league}).json()
        assert cleared == {"league_id": league, "trades_deleted": 2, "picks_reset": 1}
        restored = security_db.draft_picks.find_one({"_id": pick["_id"]})
        assert restored["current_team_id"] == teams[1] and restored["current_team_name"] == "Team B" and restored["trade_history"] == []
    finally:
        security_db.leagues.delete_one({"_id": ObjectId(empty_league)})
        clean(security_db, league, teams, players)


def test_the_qa_trade_fixtures_cover_pending_vetoed_and_executed_trades_between_two_teams(admin, security_db):
    league, teams, players = league_with_teams(security_db, 2)
    lonely, lonely_teams, lonely_players = league_with_teams(security_db, 1)
    try:
        assert call("POST", admin, "seed/pending-trade", json={"league_id": str(ObjectId())}).status_code == 404
        assert call("POST", admin, "seed/pending-trade", json={"league_id": lonely}).status_code == 400
        body = call("POST", admin, "seed/pending-trade", json={"league_id": league, "proposer_team_id": teams[1], "target_team_id": teams[0]}).json()
        assert (body["proposer_team"], body["target_team"]) == ("Team B", "Team A") and set(body["trades"]) == {"pending", "vetoed", "executed"}
        statuses = {t["status"]: t for t in security_db.trades.find({"league_id": league})}
        assert set(statuses) == {"pending", "vetoed", "executed"} and "processed_at" not in statuses["pending"] and "processed_at" in statuses["executed"]
        only = call("POST", admin, "seed/pending-trade", json={"league_id": league, "seed_terminal_fixtures": False}).json()
        assert set(only["trades"]) == {"pending"} and only["proposer_team"] == "Team A"
    finally:
        clean(security_db, lonely, lonely_teams, lonely_players)
        clean(security_db, league, teams, players)


def test_the_five_trade_workflow_scenarios_are_seeded_only_for_leagues_with_four_teams_and_picks(admin, security_db):
    league, teams, players = league_with_teams(security_db, 4)
    small, small_teams, small_players = league_with_teams(security_db, 3)
    try:
        assert call("POST", admin, "seed/trade-scenarios", params={"league_id": str(ObjectId())}).status_code == 404
        assert call("POST", admin, "seed/trade-scenarios", params={"league_id": small}).status_code == 400
        without_picks = call("POST", admin, "seed/trade-scenarios", params={"league_id": league}).json()
        assert set(without_picks["scenarios_created"]) == {"commissioner_veto"}, "scenarios that trade picks need seeded picks"
        security_db.trades.delete_many({"league_id": league})
        call("POST", admin, "seed/draft-picks", params={"league_id": league, "year": 2026, "rounds": 4})
        body = call("POST", admin, "seed/trade-scenarios", params={"league_id": league}).json()
        assert set(body["scenarios_created"]) == {"timer_auto_approve", "commissioner_veto", "league_veto", "party_cancel", "pick_chain_phase1"}
        assert body["teams"] == {"A": "Team A", "B": "Team B", "C": "Team C", "D": "Team D"}
        timer = security_db.trades.find_one({"_id": ObjectId(body["scenarios_created"]["timer_auto_approve"])})
        assert [a["asset_type"] for a in timer["assets_offered"]] == ["player", "pick"] and timer["responded_at"] and timer["status"] == "pending"
        chain = security_db.trades.find_one({"_id": ObjectId(body["scenarios_created"]["pick_chain_phase1"])})
        assert chain["assets_requested"] == [] and chain["assets_offered"][0]["pick_round"] == 4
    finally:
        clean(security_db, small, small_teams, small_players)
        clean(security_db, league, teams, players)
