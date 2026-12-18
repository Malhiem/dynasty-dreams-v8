"""Who owned and who could score for a team at any moment: ownership spans, lineup spans, week windows and the fallbacks when history is missing."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from utils import scoring_roster as sr

T0 = datetime(2026, 10, 7, tzinfo=timezone.utc)


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"roster_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


def days(n):
    return T0 + timedelta(days=n)


def test_lineup_section_names_map_to_the_scoring_positions():
    cases = {"F": "forward", "Forwards": "forward", "lw": "forward", "D": "defense", "defence": "defense", "G": "goalie", "goalies_minors": "goalie", "IR+": "ir", "injured_reserve": "ir",
             "taxi_squad": "taxi", "Minor": "minors", "bench": "bench", "anything else": "bench"}
    assert {k: sr._section_to_canonical(k) for k in cases} == cases


def test_the_season_start_comes_from_the_league_then_its_creation_date_then_a_fixed_epoch():
    assert sr._resolve_league_start_dt({"season_start_date": "2026-10-07T12:00:00Z"}) == days(0)
    assert sr._resolve_league_start_dt({"season_start_date": "garbage", "created_at": datetime(2026, 9, 1)}) == datetime(2026, 9, 1, tzinfo=timezone.utc)
    assert sr._resolve_league_start_dt({"created_at": datetime(2026, 9, 1, tzinfo=timezone(timedelta(hours=-5)))}).utcoffset() == timedelta(hours=-5)
    assert sr._resolve_league_start_dt({"created_at": "2026-09-02T00:00:00"}) == datetime(2026, 9, 2, tzinfo=timezone.utc)
    assert sr._resolve_league_start_dt({"created_at": "nope"}) == datetime(2025, 10, 1, tzinfo=timezone.utc)
    assert sr._resolve_league_start_dt(None) == datetime(2025, 10, 1, tzinfo=timezone.utc)


def test_a_week_is_a_window_from_the_season_start_and_unreadable_starts_give_none():
    assert sr.week_to_time_range({"season_start_date": "2026-10-07", "matchup_length_days": 7}, 3) == (days(14), days(21))
    assert sr.week_to_time_range({"season_start_date": "2026-10-07"}, 1) == (days(0), days(7))
    assert sr.week_to_time_range({"season_start_date": "2026-10-07", "matchup_length_days": 0}, 2) == (days(7), days(14)), "a missing or zero length falls back to a 7-day week"
    assert sr.week_to_time_range({}, 1) == (None, None)
    assert sr.week_to_time_range({"season_start_date": "not a date"}, 1) == (None, None)


def test_ownership_spans_open_close_and_answer_who_owned_whom_at_any_time():
    async def scenario(db):
        league = str(ObjectId())
        await sr.record_ownership_start(db, player_id="p1", team_id="A", league_id=league, source="draft", timestamp=days(0))
        await sr.record_ownership_end(db, player_id="p1", team_id="A", league_id=league, release_source="trade", timestamp=days(10))
        await sr.record_ownership_start(db, player_id="p1", team_id="B", league_id=league, source="trade", timestamp=days(10))
        await sr.record_ownership_start(db, player_id="p2", team_id="A", league_id=league, source="waiver", timestamp=days(5))
        return (await sr.get_owner_at(db, "p1", league, days(3)), await sr.get_owner_at(db, "p1", league, days(12)), await sr.get_owner_at(db, "p1", league, days(-1)),
                sorted(await sr.get_roster_at(db, "A", league, days(7))), await sr.get_roster_at(db, "A", league, days(11)),
                [h["team_id"] for h in await sr.get_player_ownership_history(db, "p1", league)])
    early, later, before, roster_a, roster_a_later, history = run(scenario)
    assert (early, later, before) == ("A", "B", None)
    assert roster_a == ["p1", "p2"] and roster_a_later == ["p2"]
    assert history == ["B", "A"], "newest first"


def test_releasing_a_player_nobody_recorded_creates_a_closed_span_back_to_the_season_start():
    async def scenario(db):
        league = await db.leagues.insert_one({"season_start_date": "2026-10-07"})
        lid = str(league.inserted_id)
        await sr.record_ownership_end(db, player_id="old", team_id="A", league_id=lid, release_source="drop", timestamp=days(20))
        row = await db.player_ownership_periods.find_one({"player_id": "old"})
        return row, await sr.get_owner_at(db, "old", lid, days(10)), await sr.get_owner_at(db, "old", lid, days(25))
    row, during, after = run(scenario)
    assert row["source"] == "inferred_initial" and row["acquired_at"].replace(tzinfo=timezone.utc) == days(0) and row["release_source"] == "drop"
    assert during == "A" and after is None


def test_a_player_only_scores_for_the_stretches_he_sat_in_an_active_slot():
    async def scenario(db):
        league, team = str(ObjectId()), "A"
        await sr.record_lineup_change(db, player_id="p1", team_id=team, league_id=league, new_position="forward", timestamp=days(0))
        await sr.record_lineup_change(db, player_id="p1", team_id=team, league_id=league, new_position="bench", timestamp=days(4))
        await sr.record_lineup_change(db, player_id="p1", team_id=team, league_id=league, new_position="ir", timestamp=days(6))
        flags = [await sr.is_lineup_eligible_at(db, "p1", team, league, days(d)) for d in (1, 5, 7)]
        untracked = await sr.is_lineup_eligible_at(db, "never-seen", team, league, days(1))
        history = [h["position"] for h in await sr.get_player_lineup_history(db, "p1", team, league)]
        return flags, untracked, history
    flags, untracked, history = run(scenario)
    assert flags == [True, False, False] and untracked is True and history == ["ir", "bench", "forward"]


def test_the_eligible_roster_for_a_period_needs_both_ownership_and_an_active_slot_during_it():
    async def scenario(db):
        league, team = str(ObjectId()), "A"
        for pid, start, end in (("starter", 0, None), ("benched", 0, None), ("dropped_before", 0, 3), ("added_after", 20, None), ("untracked", 0, None)):
            await sr.record_ownership_start(db, player_id=pid, team_id=team, league_id=league, source="draft", timestamp=days(start))
            if end is not None:
                await sr.record_ownership_end(db, player_id=pid, team_id=team, league_id=league, release_source="drop", timestamp=days(end))
        await sr.record_lineup_change(db, player_id="starter", team_id=team, league_id=league, new_position="defense", timestamp=days(0))
        await sr.record_lineup_change(db, player_id="benched", team_id=team, league_id=league, new_position="bench", timestamp=days(0))
        await sr.record_lineup_change(db, player_id="dropped_before", team_id=team, league_id=league, new_position="forward", timestamp=days(0))
        await sr.record_lineup_change(db, player_id="added_after", team_id=team, league_id=league, new_position="forward", timestamp=days(20))
        mid = await sr.get_eligible_roster_for_period(db, team, league, days(7), days(14))
        early = await sr.get_eligible_roster_for_period(db, team, league, days(0), days(7))
        nobody = await sr.get_eligible_roster_for_period(db, "no-team", league, days(7), days(14))
        return sorted(mid), sorted(early), nobody
    mid, early, nobody = run(scenario)
    assert mid == ["starter", "untracked"], "benched players do not score; players with no lineup history are assumed active"
    assert early == ["dropped_before", "starter", "untracked"]
    assert nobody == []


def test_the_scoring_roster_uses_history_then_the_weekly_snapshot_then_the_live_roster():
    async def scenario(db):
        league = await db.leagues.insert_one({"season_start_date": "2026-10-07", "matchup_length_days": 7, "current_week": 2})
        lid = str(league.inserted_id)
        team = str((await db.teams.insert_one({"league_id": lid, "name": "A", "roster": ["live1", "live2"], "lineup": {"live1": {"section": "forward"}}})).inserted_id)
        live = await sr.get_scoring_roster(db, team, lid)
        no_history = await sr.get_scoring_roster(db, team, lid, week=1)
        await sr.log_roster_change(db, team_id=team, league_id=lid, player_id="live1", action="add", source="draft", timestamp=days(0))
        await sr.log_roster_change(db, team_id=team, league_id=lid, player_id="bench1", action="add", source="waiver", timestamp=days(1))
        weekly = await sr.get_scoring_roster(db, team, lid, week=1)
        by_range = await sr.get_scoring_roster(db, team, lid, period_start=days(0), period_end=days(7))
        empty_range = await sr.get_scoring_roster(db, team, lid, period_start=days(-300), period_end=days(-293))
        undated = str((await db.leagues.insert_one({"name": "no season start"})).inserted_id)
        await db.scoring_rosters.insert_one({"league_id": undated, "team_id": team, "week": 9, "roster": ["snap"]})
        snapshot = await sr.get_scoring_roster(db, team, undated, week=9)
        ghost_league = await sr.get_scoring_roster(db, team, str(ObjectId()), week=9)
        missing_team = await sr.get_scoring_roster(db, str(ObjectId()), lid)
        return live, no_history, weekly, by_range, empty_range, snapshot, missing_team, ghost_league
    live, no_history, weekly, by_range, empty_range, snapshot, missing, ghost_league = run(scenario)
    assert live == ["live1", "live2"] and no_history == ["live1", "live2"]
    assert weekly == ["live1"] == by_range, "bench1 was added to the bench, so it does not score; live1 was seeded into a forward slot"
    assert empty_range == ["live1", "live2"] and snapshot == ["snap"] and missing == []
    assert ghost_league == ["live1", "live2"], "an unknown league falls through to the live roster"


def test_adds_and_removes_are_logged_and_keep_ownership_and_lineup_spans_in_step():
    async def scenario(db):
        team = str((await db.teams.insert_one({"name": "A", "lineup": {"p1": {"section": "goalies"}, "p2": "not a slot"}})).inserted_id)
        league = str(ObjectId())
        await sr.log_roster_change(db, team_id=team, league_id=league, player_id="p1", action="add", source="draft", week=1, metadata={"pick": 3}, timestamp=days(0))
        await sr.log_roster_change(db, team_id=team, league_id=league, player_id="p2", action="add", source="waiver", timestamp=days(0))
        await sr.log_roster_change(db, team_id=team, league_id=league, player_id="p1", action="remove", source="drop", timestamp=days(3))
        await sr.log_roster_change(db, team_id=team, league_id=league, player_id="p2", action="note", source="x", timestamp=days(3))
        log = await db.roster_change_log.find({}).sort("timestamp", 1).to_list(10)
        p1_lineup = await db.lineup_status_periods.find({"player_id": "p1"}).to_list(5)
        p2_lineup = await db.lineup_status_periods.find({"player_id": "p2"}).to_list(5)
        return log, p1_lineup, p2_lineup, await sr.get_owner_at(db, "p1", league, days(5)), await sr.get_owner_at(db, "p2", league, days(5)), team
    log, p1_lineup, p2_lineup, p1_owner, p2_owner, team_a = run(scenario)
    assert [(r["player_id"], r["action"]) for r in log] == [("p1", "add"), ("p2", "add"), ("p1", "remove"), ("p2", "note")] and log[0]["metadata"] == {"pick": 3}
    assert p1_lineup[0]["position"] == "goalie" and p1_lineup[0]["ended_at"].replace(tzinfo=timezone.utc) == days(3)
    assert p2_lineup[0]["position"] == "bench" and p2_lineup[0]["ended_at"] is None
    assert p1_owner is None and p2_owner == team_a


def test_week_snapshots_are_taken_once_and_a_whole_league_can_be_locked():
    async def scenario(db):
        league = {"_id": ObjectId(), "current_week": 4}
        lid = str(league["_id"])
        a = str((await db.teams.insert_one({"league_id": lid, "roster": ["x"], "lineup": {"x": {"section": "forward"}}})).inserted_id)
        await db.teams.insert_one({"league_id": lid, "roster": []})
        first = await sr.ensure_scoring_roster(db, league, a, 4)
        await db.teams.update_one({"_id": ObjectId(a)}, {"$set": {"roster": ["changed"]}})
        again = await sr.ensure_scoring_roster(db, league, a, 4)
        ghost = await sr.ensure_scoring_roster(db, league, str(ObjectId()), 4)
        created = await sr.lock_league_week(db, league)
        created_again = await sr.lock_league_week(db, league)
        other_week = await sr.lock_league_week(db, league, week=5)
        await sr.ensure_indexes(db)
        return first, again, ghost, created, created_again, other_week
    first, again, ghost, created, created_again, other_week = run(scenario)
    assert first["roster"] == ["x"] and again["roster"] == ["x"], "first write wins"
    assert ghost == {"roster": [], "lineup": {}}
    assert (created, created_again, other_week) == (1, 0, 2), "the team already snapshotted this week is skipped"
