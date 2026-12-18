"""Live-API tests for the member projections endpoint and the matchup side rail (the trade appraiser itself is admin-only: test_iter268_trade_appraisal_admin.py)."""
import os
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from httpx import AsyncClient


def _backend_url():
    env = os.path.join(os.path.dirname(__file__), "..", "..", "frontend", ".env")
    with open(env) as f:
        for line in f:
            if line.startswith("REACT_APP_BACKEND_URL="):
                return line.split("=", 1)[1].strip()
    raise RuntimeError("REACT_APP_BACKEND_URL not found")


BASE = _backend_url()


async def _login(client, email, password):
    r = await client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


async def _player_id(client, name):
    r = await client.get(f"/api/players?search={name}&limit=1")
    return r.json()["players"][0]["_id"]


async def _league_id(client, token):
    r = await client.get("/api/leagues?my_leagues=true",
                         headers={"Authorization": f"Bearer {token}"})
    return r.json()[0]["id"]


@pytest.mark.asyncio
async def test_player_projections_endpoint():
    async with AsyncClient(base_url=BASE, timeout=30) as client:
        token = await _login(client, os.environ.get("TEST_OWNER_EMAIL", "test-owner@e2e.dynastydreams.com"), os.environ.get("TEST_OWNER_PASSWORD", "e2e-owner-password"))
        lid = await _league_id(client, token)
        pid = await _player_id(client, "Connor McDavid")
        r = await client.get(
            f"/api/players/{pid}/projections?league_id={lid}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["player_id"] == pid
        assert body["projected_ros_fpts"] >= 0
        assert body["projected_week_fpts"] >= 0
        assert body["games_per_week_assumed"] == 3.5
        # ROS should generally be >> weekly when many games remain
        if body["games_remaining"] > 5:
            assert body["projected_ros_fpts"] >= body["projected_week_fpts"]


@pytest.mark.asyncio
async def test_matchup_side_rail_endpoint_shape():
    """The new /leagues/{id}/matchup-side-rail returns enriched matchups
    with per-side top_contributors + projection fields."""
    async with AsyncClient(base_url=BASE, timeout=30) as client:
        token = await _login(client, os.environ.get("TEST_OWNER_EMAIL", "test-owner@e2e.dynastydreams.com"), os.environ.get("TEST_OWNER_PASSWORD", "e2e-owner-password"))
        lid = await _league_id(client, token)
        r = await client.get(
            f"/api/leagues/{lid}/matchup-side-rail",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["league_id"] == lid
        assert "matchups" in body
        for m in body["matchups"][:3]:
            for side_key in ("away", "home"):
                side = m[side_key]
                assert "top_contributors" in side
                assert "current_fpts" in side
                assert "projected_final" in side
                assert "projected_delta" in side
                assert "games_remaining" in side
                assert isinstance(side["top_contributors"], list)
