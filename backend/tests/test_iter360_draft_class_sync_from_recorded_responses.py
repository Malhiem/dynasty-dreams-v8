"""The monthly Central Scouting sync that runs inside start-up, fed recorded draft-ranking responses on the 15th."""
import copy

import httpx
from freezegun import freeze_time

from nhl_recorded import recorded, serve
from test_iter319_server_startup import _boot


def rankings_with_edge_cases():
    data = copy.deepcopy(recorded("draft_rankings.json"))
    data["rankings"] += [
        {"firstName": "No", "lastName": "Birthday", "positionCode": "C"},
        {"firstName": "", "lastName": "", "birthDate": "2008-01-01"},
    ]
    return data


def test_on_the_fifteenth_new_prospects_are_added_once_known_ones_are_skipped_and_failed_categories_do_not_stop_the_rest(monkeypatch):
    seen = []
    serve(monkeypatch, {"/draft/rankings/2027/1": rankings_with_edge_cases(), "/draft/rankings/2027/2": 500, "/draft/rankings/2027/3": rankings_with_edge_cases(),
                        "/draft/rankings/2027/4": httpx.ConnectError("offline")}, seen)
    result = {}

    async def seed(db):
        await db.players.insert_one({"name": "gavin mckenna", "date_of_birth": "2007-12-20", "league_status": "AHL"})

    async def after(boot):
        with freeze_time("2026-12-15 12:00:00"):
            await boot.pass_of("_draft_class_monthly_sync")
        added = await boot.db.players.find({"source": "nhl_central_scouting_auto"}).to_list(100)
        result["added"] = added
        result["known"] = await boot.db.players.count_documents({"name": {"$regex": "^gavin mckenna$", "$options": "i"}})
    _boot(monkeypatch, seed=seed, after=after)
    added = result["added"]
    assert len(added) == 24, "25 recorded prospects minus the one we already had; the same names again in the goalie list are skipped; two unusable rows are ignored"
    assert result["known"] == 1
    sample = added[0]
    assert sample["league_status"] == "Draft Eligible" and sample["draft_year"] == 2027 and sample["player_type"] == "skater" and sample["nhl_id"] >= 950_000_000
    assert sample["draft_rank_final"] is not None or sample["draft_rank_midterm"] is not None
    assert len(seen) == 4, "every category is asked for, including after one has failed"


def test_on_any_other_day_the_sync_does_not_call_the_nhl(monkeypatch):
    seen = []
    serve(monkeypatch, {"/draft/rankings/": "draft_rankings.json"}, seen)

    async def after(boot):
        with freeze_time("2026-12-14 12:00:00"):
            await boot.pass_of("_draft_class_monthly_sync")
        assert await boot.db.players.count_documents({"source": "nhl_central_scouting_auto"}) == 0
    _boot(monkeypatch, after=after)
    assert seen == []


def test_in_the_spring_the_current_years_class_is_synced(monkeypatch):
    seen = []
    serve(monkeypatch, {"/draft/rankings/": {"rankings": []}}, seen)

    async def after(boot):
        with freeze_time("2027-03-15 12:00:00"):
            await boot.pass_of("_draft_class_monthly_sync")
    _boot(monkeypatch, after=after)
    assert len(seen) == 4 and all("/draft/rankings/2027/" in u for u in seen)
