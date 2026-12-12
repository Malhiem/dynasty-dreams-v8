"""Every new player needs a date of birth, and so a draft class (the year he is first draft-eligible)."""
import os
from datetime import datetime, timezone

import pytest
from bson import ObjectId

from routes import admin, admin_players
from services.player_identity import first_draft_eligible_year, identity_fields, normalize_dob
from tests.router_test_utils import isolated_router_app


def test_draft_class_follows_the_september_15_rule():
    assert first_draft_eligible_year("2006-01-01") == 2024      # turns 18 in 2024, before Sept 15
    assert first_draft_eligible_year("2006-09-15") == 2024      # 18 on September 15 counts
    assert first_draft_eligible_year("2006-09-16") == 2025      # one day later: next class
    assert first_draft_eligible_year("2007-12-31") == 2026


def test_dob_must_be_present_and_plausible():
    year = datetime.now(timezone.utc).year
    for bad in (None, "", "not a date", f"{year - 5}-01-01", "1900-01-01"):
        assert normalize_dob(bad) is None
        with pytest.raises(ValueError):
            identity_fields(bad)
    assert normalize_dob(datetime(2004, 3, 9, 12, 30)) == "2004-03-09"
    fields = identity_fields("2004-03-09T00:00:00")
    assert fields == {"birth_date": "2004-03-09", "date_of_birth": "2004-03-09", "draft_eligible_year": 2022}


@pytest.mark.asyncio
async def test_admin_cannot_add_a_player_without_a_date_of_birth():
    user = {"_id": str(ObjectId()), "role": "admin", "email": os.environ["ADMIN_EMAIL"]}
    async with isolated_router_app((admin_players, admin), user=user) as ctx:
        body = {"name": "Needs Birthday", "position": "C", "team": "SKA", "league_status": "Europe"}
        r = await ctx.client.post("/api/admin/players", json=body)
        assert r.status_code == 422 and "date_of_birth is required" in r.text
        assert await ctx.db.players.count_documents({"name": "Needs Birthday"}) == 0
        r = await ctx.client.post("/api/admin/players", json={**body, "birth_date": "2006-09-16"})
        assert r.status_code == 200, r.text
        saved = await ctx.db.players.find_one({"name": "Needs Birthday"})
        assert saved["birth_date"] == "2006-09-16" and saved["draft_eligible_year"] == 2025
        r = await ctx.client.post("/api/admin/players", json={**body, "name": "Alias Birthday", "date_of_birth": "2005-02-02"})
        assert r.status_code == 200, r.text                                   # the older field name is still accepted


def test_career_rows_are_the_nhl_profile_season_totals():
    from services.career_seasons import career_rows
    raw = {"seasonTotals": [
        {"season": 20242025, "gameTypeId": 2, "leagueAbbrev": "NHL", "teamName": {"default": "Edmonton Oilers"},
         "gamesPlayed": 67, "goals": 32, "assists": 100, "points": 132, "plusMinus": 12, "pim": 24, "powerPlayPoints": 40, "shots": 190},
        {"season": 20232024, "gameTypeId": 2, "leagueAbbrev": "NHL", "teamName": {"default": "Edmonton Oilers"},
         "gamesPlayed": 76, "goals": 32, "assists": 100},
        {"season": 20232024, "gameTypeId": 3, "leagueAbbrev": "NHL", "gamesPlayed": 25, "goals": 10},      # playoffs: left out
        {"season": 20222023, "gameTypeId": 2, "leagueAbbrev": "OHL", "gamesPlayed": 60, "goals": 50},      # not the NHL: left out
    ]}
    out = career_rows(raw, is_goalie=False)
    assert [r["season"] for r in out["rows"]] == ["2023-24", "2024-25"]
    assert out["rows"][1] == {"season": "2024-25", "team": "Edmonton Oilers", "GP": 67, "G": 32, "A": 100, "PTS": 132,
                              "+/-": 12, "PIM": 24, "PPP": 40, "SOG": 190}
    assert "PTS" not in out["rows"][0]                                  # a stat the profile lacks is absent, not zero
    assert career_rows({}, is_goalie=True) == {"columns": ["GP", "W", "L", "OTL", "GAA", "SV%", "SO"], "rows": []}
