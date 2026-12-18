"""Trade-rule helpers (review period, deadline, asset checks) and the validation chain of an in-draft pick-trade proposal."""
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId
from fastapi import HTTPException

from routes.trades import _check_trade_assets, _enforce_trade_deadline, _resolve_review_period_hours
from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401


def test_the_review_period_prefers_days_then_legacy_hours_then_a_one_day_default():
    hours = _resolve_review_period_hours
    assert hours({}) == 24
    assert hours({"transactions_config": {"trades": {"review_period_days": 3}}}) == 72
    assert hours({"transactions_config": {"trades": {"review_period_days": 99}}}) == 168, "capped at a week"
    assert hours({"transactions_config": {"trades": {"review_period_days": -4}}}) == 0
    assert hours({"transactions_config": {"trades": {"review_period_days": 0}}}) == 0, "zero days means no review window"
    assert hours({"trade_review_period_days": 2}) == 48
    assert hours({"transactions_config": {"trades": {"review_period_days": "two", "review_period_hours": 12}}}) == 12
    assert hours({"transactions_config": {"trades": {"review_period_hours": "soon"}}, "trade_review_period_hours": 6}) == 6
    assert hours({"trade_review_period_hours": 36}) == 36
    assert hours({"trade_review_period_hours": "never"}) == 24
    assert hours({"trade_review_period_days": "x", "trade_review_period_hours": 5}) == 5


def refused(league):
    with pytest.raises(HTTPException) as caught:
        _enforce_trade_deadline(league)
    assert caught.value.status_code == 400
    return caught.value.detail


def test_proposals_are_locked_after_an_exact_deadline_or_a_deadline_week_but_malformed_values_never_lock_a_league():
    past, future = datetime.now(timezone.utc) - timedelta(hours=1), datetime.now(timezone.utc) + timedelta(hours=1)
    assert "has passed" in refused({"trade_deadline_at": past.isoformat()})
    assert "has passed" in refused({"trade_deadline_at": past.strftime("%Y-%m-%dT%H:%M:%SZ")})
    assert "has passed" in refused({"trade_deadline_at": past.replace(tzinfo=None).isoformat()}), "a time without a zone is read as UTC"
    _enforce_trade_deadline({"trade_deadline_at": future.isoformat()})
    _enforce_trade_deadline({"trade_deadline_at": "someday"})
    _enforce_trade_deadline({})
    assert refused({"trade_deadline_week": 8, "current_week": 9})
    _enforce_trade_deadline({"trade_deadline_week": 8, "current_week": 8})
    _enforce_trade_deadline({"trade_deadline_week": "eight", "current_week": 9})
    _enforce_trade_deadline({"trade_deadline_week": 8})
    _enforce_trade_deadline({"current_week": 9})
    assert refused({"trade_deadline_at": "someday", "trade_deadline_week": 3, "current_week": 5}), "an unreadable date falls back to the week rule"


def test_pick_trade_assets_must_be_well_formed_include_a_pick_and_only_offer_rostered_players():
    mine, theirs = {"roster": ["p1", ObjectId("5f0000000000000000000001")]}, {"roster": ["p2"]}
    pick = {"type": "pick", "round": 1}

    def detail(a, b):
        with pytest.raises(HTTPException) as caught:
            _check_trade_assets(a, b, mine, theirs)
        assert caught.value.status_code == 400
        return caught.value.detail

    assert detail("p1", []) == "Trade assets must be lists"
    assert detail([pick, "p1"], []) == "Trade assets must be objects"
    assert "At least one pick" in detail([{"type": "player", "player_id": "p1"}], [])
    assert "not on that team's roster" in detail([pick, {"type": "player", "player_id": "p2"}], [])
    assert "not on that team's roster" in detail([pick], [{"type": "player", "player_id": "p1"}])
    _check_trade_assets([pick, {"type": "player", "player_id": "p1"}, {"type": "player", "player_id": "5f0000000000000000000001"}], [{"type": "player", "player_id": "p2"}], mine, theirs)


def propose(headers, league, **body):
    return requests.post(f"{API_URL}/api/drafts/{league}/propose-pick-trade", headers=headers, json=body, timeout=15)


def test_an_in_draft_pick_trade_proposal_is_validated_step_by_step_before_it_is_stored(private_team, security_users, security_db):
    league, commissioner, mine = private_team["league_id"], private_team["owner"], private_team["id"]
    manager = security_users()
    rival = str(security_db.teams.insert_one({"league_id": league, "name": "Rival", "owner_id": manager["id"], "roster": []}).inserted_id)
    foreign = str(security_db.teams.insert_one({"league_id": str(ObjectId()), "name": "Elsewhere", "owner_id": "x", "roster": []}).inserted_id)
    pick = {"type": "pick", "round": 2, "year": 2027}
    base = {"proposer_team_id": mine, "receiver_team_id": rival, "proposer_assets": [pick], "receiver_assets": []}
    try:
        assert propose(security_users()["headers"], league, **base).status_code == 403, "outsiders cannot propose"
        assert requests.post(f"{API_URL}/api/drafts/{league}/propose-pick-trade", headers=commissioner["headers"], json=[1], timeout=10).status_code == 400
        assert propose(commissioner["headers"], league, **{**base, "proposer_assets": "pick"}).json()["detail"] == "Trade assets must be lists"
        assert "required" in propose(commissioner["headers"], league, **{**base, "receiver_team_id": ""}).json()["detail"]
        assert propose(commissioner["headers"], league, **{**base, "proposer_assets": ["pick"]}).json()["detail"] == "Trade assets must be objects"
        assert "At least one pick" in propose(commissioner["headers"], league, **{**base, "proposer_assets": [{"type": "player", "player_id": "p"}]}).json()["detail"]
        assert propose(commissioner["headers"], league, **{**base, "receiver_team_id": str(ObjectId())}).status_code == 404
        assert propose(commissioner["headers"], league, **{**base, "receiver_team_id": "garbage"}).status_code == 404
        assert "belong to this league" in propose(commissioner["headers"], league, **{**base, "receiver_team_id": foreign}).json()["detail"]
        assert "cannot trade with itself" in propose(commissioner["headers"], league, **{**base, "receiver_team_id": mine}).json()["detail"]
        wrong_side = propose(manager["headers"], league, **base)
        assert wrong_side.status_code == 403 and "proposing team's owner" in wrong_side.json()["detail"], "a manager cannot propose for another team"
        assert "A traded player is not on" in propose(commissioner["headers"], league, **{**base, "receiver_assets": [{"type": "player", "player_id": "ghost"}]}).json()["detail"]
        assert "Invalid response deadline" in propose(commissioner["headers"], league, **base, response_deadline="whenever").json()["detail"]
        assert security_db.trades.count_documents({"league_id": league}) == 0, "nothing is stored until every check passes"
        ok = propose(commissioner["headers"], league, **base, proposer_team_name="Fixture", receiver_team_name="Rival", response_deadline="1d")
        assert ok.status_code == 200, ok.text
        stored = security_db.trades.find_one({"league_id": league})
        assert stored["status"] == "pending_acceptance" and stored["awaiting_team_id"] == rival and stored["is_in_draft_pick_trade"] is True and stored["response_deadline"] == "1d" and stored["response_expires_at"]
    finally:
        security_db.trades.delete_many({"league_id": league})
        security_db.teams.delete_many({"_id": {"$in": [ObjectId(rival), ObjectId(foreign)]}})
