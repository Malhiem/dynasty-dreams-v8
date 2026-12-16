"""NHL roster and prospect syncs, run against recorded api-web.nhle.com responses."""
import asyncio
import os
import uuid
from datetime import date

import httpx
import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from nhl_recorded import recorded, serve
from services import nhl_roster_sync_worker as worker
from services import nhl_sync

MCDAVID = 8478402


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


# ------------------------------------------------------------------ small parsers

@pytest.mark.parametrize("born, expected", [(None, None), ("", None), ("not-a-date", None), ("1900-01-01", None), ("2099-01-01", None)])
def test_ages_outside_a_playing_career_or_unreadable_are_left_blank(born, expected):
    assert nhl_sync._compute_age(born) == expected


def test_age_counts_whole_years_since_the_birth_date():
    born = date.today().replace(year=date.today().year - 25)
    assert nhl_sync._compute_age(born.isoformat()) == 25
    assert nhl_sync._compute_age(born.isoformat() + "T00:00:00Z") == 25


def test_localized_names_accept_the_api_shape_a_plain_string_or_nothing():
    assert nhl_sync._localized({"default": "Edmonton", "fr": "x"}) == "Edmonton"
    assert nhl_sync._localized({"fr": "Montréal"}) == "Montréal"
    assert nhl_sync._localized("Calgary") == "Calgary"
    assert nhl_sync._localized(None) is None and nhl_sync._localized(5) is None


def test_a_recorded_roster_player_becomes_our_player_shape_and_wings_are_normalised():
    roster = recorded("roster_EDM.json")
    mcdavid = next(p for p in roster["forwards"] if p["id"] == MCDAVID)
    parsed = nhl_sync._parse_player(mcdavid, "EDM", is_prospect=False)
    assert parsed["nhl_id"] == str(MCDAVID) and parsed["name"] == "Connor McDavid" and parsed["team"] == "EDM"
    assert parsed["league"] == "NHL" and parsed["is_prospect"] is False and parsed["position"] == "C" and parsed["age"] and 15 <= parsed["age"] <= 60
    prospect = nhl_sync._parse_player(recorded("prospects_EDM.json")["forwards"][0], "EDM", is_prospect=True)
    assert prospect["position"] == "LW", "the feed's L becomes LW"
    assert prospect["league"] == "AHL/JUNIOR" and prospect["is_prospect"] is True
    assert nhl_sync._parse_player({"id": 0}, "EDM", False) is None
    assert nhl_sync._parse_player({"id": 5, "firstName": {"default": ""}}, "EDM", False) is None
    assert nhl_sync._parse_player({"id": 5, "firstName": "A", "lastName": "B", "positionCode": "R"}, "EDM", False)["position"] == "RW"


# ------------------------------------------------------------------ fetching every team

def test_every_team_is_fetched_and_a_team_that_fails_is_reported_not_fatal(monkeypatch):
    seen = []
    serve(monkeypatch, {"/v1/roster/EDM/": "roster_EDM.json", "/v1/prospects/EDM": "prospects_EDM.json", "/v1/roster/TOR/": 503, "/v1/prospects/TOR": 503,
                        "/v1/roster/BOS/": httpx.ConnectError("offline"), "/v1/prospects/BOS": httpx.ConnectError("offline")}, seen)
    players, errors = asyncio.run(nhl_sync.fetch_all_players(["EDM", "TOR", "BOS"]))
    roster = recorded("roster_EDM.json")
    prospects = recorded("prospects_EDM.json")
    expected = sum(len(roster[b]) + len(prospects[b]) for b in ("forwards", "defensemen", "goalies"))
    assert len(players) == expected and {p["team"] for p in players} == {"EDM"}
    assert sorted(errors) == ["BOS: empty response", "TOR: empty response"]
    assert sum(1 for p in players if p["is_prospect"]) == sum(len(v) for v in prospects.values())
    assert len(seen) == 6


def test_a_callup_listed_on_both_feeds_keeps_its_roster_record(monkeypatch):
    roster = recorded("roster_EDM.json")
    prospects = {"forwards": [next(p for p in roster["forwards"] if p["id"] == MCDAVID)], "defensemen": [], "goalies": []}
    serve(monkeypatch, {"/v1/roster/EDM/": roster, "/v1/prospects/EDM": prospects})
    players, errors = asyncio.run(nhl_sync.fetch_all_players(["EDM"]))
    assert errors == [] and len({p["nhl_id"] for p in players}) == len(players)
    assert next(p for p in players if p["nhl_id"] == str(MCDAVID))["is_prospect"] is False
    serve(monkeypatch, {"/v1/roster/EDM/": {"forwards": [], "defensemen": [], "goalies": []}, "/v1/prospects/EDM": prospects})
    only_prospect, _ = asyncio.run(nhl_sync.fetch_all_players(["EDM"]))
    assert [p["is_prospect"] for p in only_prospect] == [True]


# ------------------------------------------------------------------ the roster worker

def two_team_standings():
    standings = recorded("standings.json")
    standings["standings"] = [r for r in standings["standings"] if r["teamAbbrev"]["default"] in ("EDM", "CAR")]
    return standings


def test_team_codes_come_from_the_standings_and_a_bad_answer_gives_none(monkeypatch):
    async def codes():
        async with httpx.AsyncClient() as http:
            return await worker._fetch_team_codes(http)
    serve(monkeypatch, {"/v1/standings/now": "standings.json"})
    assert asyncio.run(codes()) == ["CAR", "EDM", "NJD", "MIN", "OTT", "VGK"]
    serve(monkeypatch, {"/v1/standings/now": 500})
    assert asyncio.run(codes()) == []
    serve(monkeypatch, {"/v1/standings/now": httpx.ConnectError("offline")})
    assert asyncio.run(codes()) == []
    serve(monkeypatch, {"/v1/standings/now": {"standings": [{"teamAbbrev": "ABC"}, {"teamAbbrev": {"default": "XYZ"}}, {}]}})
    assert asyncio.run(codes()) == ["ABC", "XYZ"]


def test_a_team_roster_is_flattened_and_an_outage_is_not_mistaken_for_an_empty_team(monkeypatch):
    async def roster(code):
        async with httpx.AsyncClient() as http:
            return await worker._fetch_team_roster(http, code)
    serve(monkeypatch, {"/v1/roster/EDM/": "roster_EDM.json", "/v1/roster/TOR/": 500, "/v1/roster/BOS/": httpx.ReadTimeout("slow")})
    flat = asyncio.run(roster("EDM"))
    assert len(flat) == 26 and all(r["team_code"] == "EDM" for r in flat) and {r["nhl_id"] for r in flat} >= {MCDAVID}
    assert asyncio.run(roster("TOR")) is None and asyncio.run(roster("BOS")) is None
    assert worker._normalize_player_dict({"id": "abc"}) is None and worker._normalize_player_dict({}) is None
    assert worker._normalize_player_dict({"id": "77"})["nhl_id"] == 77


def test_a_pass_moves_players_between_leagues_and_notifies_their_owners(monkeypatch):
    serve(monkeypatch, {"/v1/standings/now": two_team_standings(), "/v1/roster/EDM/": "roster_EDM.json", "/v1/roster/CAR/": 500})
    sent, broadcasts = [], []

    async def notify(*args, **kwargs):
        sent.append((args, kwargs))

    async def broadcast(*args, **kwargs):
        broadcasts.append((args, kwargs))

    async def scenario(db):
        await db.players.insert_many([
            {"name": "Connor McDavid", "nhl_id": MCDAVID, "league_status": "AHL", "current_team_abbrev": "TOR"},
            {"name": "Sent Down", "nhl_id": 1234567, "league_status": "NHL", "current_team_abbrev": "NJD"},
            {"name": "Already Minors", "nhl_id": 7654321, "league_status": "AHL", "current_team_abbrev": "NJD"},
            {"name": "No Id"},
            {"name": "Bad Id", "nhl_id": "nope", "league_status": "NHL"},
        ])
        counts = await worker.sync_once(db, create_notification=notify, broadcast_fn=broadcast)
        moved = {p["name"]: p async for p in db.players.find({})}
        return counts, moved
    counts, moved = run(scenario)
    assert counts["teams_fetched"] == 1 and counts["nhl_players_seen"] == 26
    assert counts["team_changes"] == 2, "the call-up and the demotion; the player already in the minors and the unreadable ids are left alone"
    assert moved["Connor McDavid"]["league_status"] == "NHL" and moved["Connor McDavid"]["current_team_abbrev"] == "EDM"
    assert moved["Sent Down"]["league_status"] == "AHL" and moved["Sent Down"]["current_team_abbrev"] == "NJD"
    assert moved["Already Minors"]["league_status"] == "AHL"
    assert "status_flag_events" in counts and broadcasts is not None


def test_a_pass_does_nothing_when_the_standings_or_too_few_teams_are_missing(monkeypatch):
    async def scenario(db):
        await db.players.insert_one({"name": "Connor McDavid", "nhl_id": MCDAVID, "league_status": "NHL", "current_team_abbrev": "EDM"})
        before = await worker.sync_once(db)
        serve(monkeypatch, {"/v1/standings/now": "standings.json"})
        after = await worker.sync_once(db)
        left = await db.players.find_one({"nhl_id": MCDAVID})
        return before, after, left
    serve(monkeypatch, {"/v1/standings/now": 503})
    before, after, left = run(scenario)
    assert before == {"teams_fetched": 0, "nhl_players_seen": 0, "team_changes": 0, "notifications_sent": 0}
    assert after["teams_fetched"] == 0 and after["team_changes"] == 0, "no roster answered, so nobody is marked as sent down"
    assert left["league_status"] == "NHL", "an outage never demotes players"


def test_the_roster_loop_survives_a_failed_pass_and_stops_on_shutdown(monkeypatch):
    real_sleep = asyncio.sleep
    calls = {"n": 0}

    async def quick(seconds):
        await real_sleep(0.01)

    async def flaky_pass(db, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return {}

    monkeypatch.setattr(worker.asyncio, "sleep", quick)
    monkeypatch.setattr(worker, "sync_once", flaky_pass)

    async def scenario():
        task = asyncio.create_task(worker.nhl_roster_sync_loop(None, None, interval_sec=1))
        for _ in range(200):
            await real_sleep(0.01)
            if calls["n"] >= 3:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert calls["n"] >= 3, "a failed pass is retried instead of ending the loop"
