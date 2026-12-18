"""Official season totals, run through the real NHL client library against recorded stats-API responses."""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from nhl_recorded import recorded, serve
from services import season_totals

SEASON = {"id": "20262027", "label": "2026-2027", "short": "2026-27", "start_year": 2026}
MCDAVID, DRAISAITL, REILLY, MARKSTROM = 8478402, 8477934, 8476422, 8474593


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"nhl_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def first_page_only(name):
    """The stats API pages with `start`; the recorded page answers the first request and an empty page the next."""
    def answer(request):
        if request.url.params.get("start", "0") != "0":
            return httpx.Response(200, json={"data": [], "total": recorded(name)["total"]})
        return httpx.Response(200, json=recorded(name))
    return answer


def stats_routes(**overrides):
    routes = {"/skater/summary": first_page_only("stats_skater.json"), "/skater/realtime": first_page_only("stats_skater_realtime.json"),
              "/goalie/summary": first_page_only("stats_goalie.json"), "/skater/faceoffwins": 500}
    routes.update(overrides)
    return routes


def test_the_official_rows_are_read_page_by_page_and_a_failed_extra_report_is_only_skipped(monkeypatch):
    serve(monkeypatch, stats_routes())
    rows = season_totals.fetch_official_rows(SEASON["id"])
    assert [r["playerId"] for r in rows["skaters"]] == [r["playerId"] for r in recorded("stats_skater.json")["data"]] and MCDAVID in {r["playerId"] for r in rows["skaters"]}
    assert [r["playerId"] for r in rows["goalies"]] == [MARKSTROM, 8481033, 8482661]
    assert REILLY in rows["realtime"] and rows["faceoffs"] is None, "the faceoff report failed, so faceoffs are not updated this run"
    serve(monkeypatch, stats_routes(**{"/skater/realtime": 500}))
    assert season_totals.fetch_official_rows(SEASON["id"])["realtime"] is None


def test_a_report_missing_the_fields_we_read_is_named_so_a_renamed_column_is_noticed():
    assert season_totals.missing_report_fields({"realtime": {1: {"hits": 3, "blockedShots": 1}}, "faceoffs": {1: {"totalFaceoffWins": 4}}}) == []
    assert season_totals.missing_report_fields({"realtime": {1: {"hits": 3}}, "faceoffs": {1: {"faceoffWins": 4}}}) == ["realtime.blockedShots", "faceoffwins.totalFaceoffWins"]
    assert season_totals.missing_report_fields({}) == []


def test_a_refresh_writes_each_players_official_line_archives_last_season_and_zeroes_players_with_no_games(monkeypatch):
    serve(monkeypatch, stats_routes())
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)

    async def scenario(db):
        await db.players.insert_many([
            {"name": "Connor McDavid", "nhl_id": MCDAVID, "position": "C", "player_type": "skater", "season": "2025-2026", "games_played": 82, "goals": 40},
            {"name": "Leon Draisaitl", "nhl_id": DRAISAITL, "position": "C", "player_type": "skater", "season": "2026-2027"},
            {"name": "Jacob Markstrom", "nhl_id": MARKSTROM, "position": "G", "player_type": "goalie", "season": "2026-2027"},
            {"name": "Retired Skater", "nhl_id": 1, "position": "C", "player_type": "skater", "season": "2025-2026", "stats_source": "nhl_official", "games_played": 10, "goals": 3},
        ])
        summary = await season_totals.refresh_official_totals(db, season=SEASON, now=now)
        rows = {p["name"]: p async for p in db.players.find({})}
        return summary, rows, await db.player_season_stats.find({}).to_list(20), await db.system_state.find_one({"_id": "season_totals"})
    summary, rows, history, state = run(scenario)
    mc = recorded("stats_skater.json")["data"][0]
    assert summary["ok"] is True and summary["updated"] == 3 and summary["rows"] == 6 and summary["not_in_our_players"] == 3
    assert summary["hits_and_blocks"] is True and summary["faceoffs"] is False and summary["archived_previous_season"] == 2
    assert rows["Connor McDavid"]["goals"] == mc["goals"] == 22 and rows["Connor McDavid"]["games_played"] == mc["gamesPlayed"] and rows["Connor McDavid"]["season"] == "2026-2027"
    assert rows["Connor McDavid"]["stats_source"] == "nhl_official"
    assert rows["Leon Draisaitl"]["points"] == recorded("stats_skater.json")["data"][1]["points"]
    assert rows["Jacob Markstrom"]["wins"] == 14 and rows["Jacob Markstrom"]["saves"] == 451
    assert rows["Retired Skater"]["games_played"] == 0 and rows["Retired Skater"]["goals"] == 0 and summary["reset_to_zero"] >= 1
    seasons = {(h["nhl_id"], h["season"]) for h in history}
    assert (MCDAVID, "2025-26") in seasons and (MCDAVID, "2026-27") in seasons, "last season is kept next to this season's row"
    assert state["latest"]["ok"] is True


def test_a_refresh_refuses_to_write_when_the_nhl_sends_far_too_little_or_nothing(monkeypatch):
    now = datetime.now(timezone.utc)

    async def scenario(db):
        await db.players.insert_many([{"name": f"P{i}", "nhl_id": 100 + i, "goals": 5} for i in range(40)])
        thin = await season_totals.refresh_official_totals(db, season=SEASON, now=now)
        erroring = await season_totals.refresh_official_totals(db, season=SEASON, now=now, fetcher=lambda season_id: (_ for _ in ()).throw(RuntimeError("down")))
        return thin, erroring, await db.players.count_documents({"goals": 5})
    serve(monkeypatch, stats_routes())
    thin, erroring, untouched = run(scenario)
    assert thin["ok"] is False and "not writing" in thin["error"] and thin["rows"] == 6
    assert erroring["ok"] is False and erroring["error"] == "fetch failed: down"
    assert untouched == 40, "a bad response never zeroes the league"


def test_the_totals_loop_survives_failures_and_stops_on_shutdown(monkeypatch):
    real_sleep = asyncio.sleep
    calls = {"n": 0}

    async def quick(seconds):
        await real_sleep(0.01)

    async def flaky(db, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return {"ok": True}
    monkeypatch.setattr(season_totals.asyncio, "sleep", quick)
    monkeypatch.setattr(season_totals, "refresh_official_totals", flaky)

    async def scenario(db):
        task = asyncio.create_task(season_totals.season_totals_loop(db, interval_sec=0, first_delay=0))
        for _ in range(400):
            await real_sleep(0.01)
            if calls["n"] >= 3:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(scenario)
    assert calls["n"] >= 3
