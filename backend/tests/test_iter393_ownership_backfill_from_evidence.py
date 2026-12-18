"""Rebuilding who owned a player, and when, from trades, the activity feed and the roster change log; and the honest labels it gives gaps."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from utils import backfill_ownership as bo

T0 = datetime(2026, 10, 1, tzinfo=timezone.utc)


def at(days):
    return T0 + timedelta(days=days)


@pytest.fixture()
def world():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], io_loop=loop)
    db = client[f"backfill_{uuid.uuid4().hex[:10]}"]
    try:
        yield {"db": db, "run": loop.run_until_complete}
    finally:
        loop.run_until_complete(client.drop_database(db.name))
        client.close()
        loop.close()
        asyncio.set_event_loop(None)


def test_trade_evidence_comes_from_the_move_list_else_the_parties_else_the_assets_and_needs_a_date(world):
    db, run = world["db"], world["run"]
    base = {"league_id": "L", "status": "executed"}
    run(db.trades.insert_many([
        {**base, "processed_at": at(1).isoformat(), "execution_moves": [{"player_id": "p1", "from": "A", "to": "B"}, {"player_id": "p2", "from": "A"}, "junk"]},
        {**base, "executed_at": at(2), "is_multi_party": True, "execution_moves": [], "parties": [
            {"team_id": "A", "sends": [{"player_id": "p3", "to_team_id": "B"}, {"player_id": "p4"}, "junk"]}, "junk", {"team_id": "B", "sends": [{"player_id": "p5", "to_team_id": "C"}]}]},
        {**base, "submitted_at": at(3).isoformat(), "execution_moves": [], "proposer_team_id": "A", "target_team_id": "B",
         "assets_offered": [{"player_id": "p6"}, {"asset_type": "pick"}, "junk"], "assets_requested": [{"player_id": "p7"}]},
        {**base, "processed_at": at(4).isoformat(), "execution_moves": [], "proposer_team_id": "A"},
        {**base, "execution_moves": [{"player_id": "p8", "from": "A", "to": "B"}]},
        {"league_id": "L", "status": "vetoed", "processed_at": at(5).isoformat(), "execution_moves": [{"player_id": "p9", "from": "A", "to": "B"}]},
        {"league_id": "other", "status": "executed", "processed_at": at(5).isoformat(), "execution_moves": [{"player_id": "p10", "from": "A", "to": "B"}]},
    ]))
    events = run(bo._extract_trade_events(db, "L"))
    moves = sorted((e["player_id"], e["from_team"], e["to_team"]) for e in events)
    assert moves == [("p1", "A", "B"), ("p3", "A", "B"), ("p5", "B", "C"), ("p6", "A", "B"), ("p7", "B", "A")]
    assert all(e["evidence"] == "trade" and e["source"] == "trade" and e["trade_id"] for e in events)


def test_activity_and_change_log_events_need_a_player_a_team_and_a_date(world):
    db, run = world["db"], world["run"]
    run(db.activity_feed.insert_many([
        {"league_id": "L", "event_type": "roster_add", "metadata": {"player_id": "p1", "team_id": "A"}, "created_at": at(1)},
        {"league_id": "L", "event_type": "roster_drop", "metadata": {"player_id": "p1", "team_id": "A"}, "created_at": at(2).isoformat()},
        {"league_id": "L", "event_type": "roster_add", "metadata": {"player_id": "p2"}, "created_at": at(1)},
        {"league_id": "L", "event_type": "roster_add", "metadata": {"player_id": "p3", "team_id": "A"}, "created_at": "not a date"},
        {"league_id": "L", "event_type": "trade_executed", "metadata": {"player_id": "p4", "team_id": "A"}, "created_at": at(1)},
    ]))
    run(db.roster_change_log.insert_many([
        {"league_id": "L", "player_id": "p5", "team_id": "B", "action": "add", "source": "waiver", "timestamp": at(3)},
        {"league_id": "L", "player_id": "p5", "team_id": "B", "action": "remove", "timestamp": at(4)},
        {"league_id": "L", "player_id": "p6", "team_id": "B", "action": "swap", "timestamp": at(4)},
        {"league_id": "L", "player_id": "p7", "action": "add", "timestamp": at(4)},
    ]))
    feed = run(bo._extract_activity_events(db, "L"))
    assert [(e["player_id"], e["source"], e["from_team"], e["to_team"]) for e in feed] == [("p1", "add", None, "A"), ("p1", "drop", "A", None)]
    log = run(bo._extract_roster_change_log_events(db, "L"))
    assert [(e["player_id"], e["source"], e["from_team"], e["to_team"]) for e in log] == [("p5", "waiver", None, "B"), ("p5", "drop", "B", None)]


def test_duplicate_evidence_is_collapsed_keeping_the_most_trustworthy_source():
    ts = at(1)
    kept = bo._deduplicate_events([
        {"player_id": "p", "from_team": "A", "to_team": "B", "timestamp": ts, "evidence": "activity_feed"},
        {"player_id": "p", "from_team": "A", "to_team": "B", "timestamp": ts, "evidence": "trade"},
        {"player_id": "p", "from_team": "A", "to_team": "B", "timestamp": ts, "evidence": "roster_change_log"},
        {"player_id": "p", "from_team": "A", "to_team": "C", "timestamp": ts, "evidence": "activity_feed"},
    ])
    assert sorted((e["to_team"], e["evidence"]) for e in kept) == [("B", "trade"), ("C", "activity_feed")]


def test_ownership_periods_close_on_departure_and_label_every_gap_in_the_evidence():
    start = at(-30)
    events = [
        {"player_id": "p1", "to_team": "A", "from_team": None, "timestamp": at(1), "source": "add", "evidence": "activity_feed"},
        {"player_id": "p1", "from_team": "A", "to_team": "B", "timestamp": at(5), "source": "trade", "evidence": "trade"},
        {"player_id": "p2", "from_team": "A", "to_team": None, "timestamp": at(2), "source": "drop", "evidence": "activity_feed"},
        {"player_id": "p3", "to_team": "A", "from_team": None, "timestamp": at(1), "source": "add", "evidence": "activity_feed"},
        {"player_id": "p3", "to_team": "A", "from_team": None, "timestamp": at(2), "source": "add", "evidence": "roster_change_log"},
        {"player_id": "p4", "to_team": "C", "from_team": None, "timestamp": at(2), "source": "add", "evidence": "activity_feed"},
    ]
    rosters = {"A": ["p5"], "B": ["p1"], "C": []}
    periods = bo._build_ownership_periods(events, rosters, start)
    by = lambda pid: [p for p in periods if p["player_id"] == pid]
    first, second = by("p1")
    assert (first["team_id"], first["acquired_at"], first["released_at"], first["release_source"]) == ("A", at(1), at(5), "trade")
    assert (second["team_id"], second["released_at"]) == ("B", None) and "_note" not in second, "still on his team's roster"
    (dropped,) = by("p2")
    assert dropped["evidence"] == "inferred_pre_history" and dropped["acquired_at"] == start and dropped["released_at"] == at(2)
    corrected = by("p3")
    assert [p["release_source"] for p in corrected] == ["data_correction", None] and corrected[0]["released_at"] == at(2)
    (vanished,) = by("p4")
    assert vanished["released_at"] is None and vanished["_note"] == "player_not_on_current_roster_but_no_release_event"
    (baseline,) = by("p5")
    assert baseline["evidence"] == "inferred_baseline" and baseline["acquired_at"] == start and baseline["source"] == "inferred"
    assert bo._build_ownership_periods([{"player_id": "p", "from_team": "A", "to_team": None, "timestamp": at(1), "source": "drop"}], {}, None)[0]["evidence"] == "unknown"
    assert bo._build_ownership_periods([], {"A": ["q"]}, None)[0]["acquired_at"] == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_lineup_periods_use_todays_sections_and_put_unlisted_players_on_the_bench():
    now = at(10)
    periods = bo._build_lineup_periods(
        {"A": {"p1": {"section": "Forwards"}, "p2": {"section": "IR"}, "p3": "legacy", "gone": {"section": "forward"}, "p4": {"section": "G"}}},
        {"A": ["p1", "p2", "p3", "p4", "p5"]}, now, "L")
    positions = {p["player_id"]: (p["position"], p["evidence"]) for p in periods}
    assert positions == {"p1": ("forward", "current_state"), "p2": ("ir", "current_state"), "p3": ("bench", "current_state"),
                         "p4": ("goalie", "current_state"), "p5": ("bench", "current_state_default")}
    assert all(p["started_at"] == now and p["ended_at"] is None and p["league_id"] == "L" for p in periods)


@pytest.mark.parametrize("section,position", [
    ("forward", "forward"), ("C", "forward"), ("W", "forward"), ("Defence", "defense"), ("d", "defense"), ("goalies_minors", "goalie"),
    ("IR+", "ir"), ("injured_reserve", "ir"), ("taxi_squad", "taxi"), ("Minor", "minors"), ("bench", "bench"), ("anything", "bench"),
])
def test_section_names_map_to_canonical_positions(section, position):
    assert bo._section_to_position(section) == position


def test_timestamps_and_league_start_are_read_from_strings_datetimes_and_garbage():
    assert bo._parse_timestamp(None) is None and bo._parse_timestamp("nope") is None and bo._parse_timestamp(5) is None
    assert bo._parse_timestamp("2026-10-01T00:00:00Z") == T0 and bo._parse_timestamp("2026-10-01") == T0
    assert bo._parse_timestamp(datetime(2026, 10, 1)) == T0 and bo._parse_timestamp(T0) is T0
    assert bo._resolve_league_start({"season_start_date": "2026-09-15", "created_at": T0}) == datetime(2026, 9, 15, tzinfo=timezone.utc)
    assert bo._resolve_league_start({"season_start_date": "garbage", "created_at": T0}) == T0
    assert bo._resolve_league_start({}) is None


def test_a_backfill_replaces_only_its_own_records_reports_what_it_found_and_a_dry_run_writes_nothing(world):
    db, run = world["db"], world["run"]
    league = str(run(db.leagues.insert_one({"name": "History", "season_start_date": "2026-09-01"})).inserted_id)
    team = str(run(db.teams.insert_one({"league_id": league, "name": "A", "roster": ["p1", "p2"], "lineup": {"p1": {"section": "forward"}}})).inserted_id)
    run(db.activity_feed.insert_one({"league_id": league, "event_type": "roster_add", "metadata": {"player_id": "p1", "team_id": team}, "created_at": at(1)}))
    run(db.player_ownership_periods.insert_many([{"league_id": league, "player_id": "old", "backfilled": True}, {"league_id": league, "player_id": "manual"}]))
    dry = run(bo.backfill_league_ownership(db, league, dry_run=True))
    assert dry["dry_run"] is True and dry["events_by_source"] == {"trade": 0, "activity_feed": 1, "roster_change_log": 0}
    assert dry["ownership_periods_created"] == 2 and dry["lineup_periods_created"] == 2 and dry["teams_processed"] == 1
    assert dry["evidence_breakdown"] == {"activity_feed": 1, "inferred_baseline": 1} and dry["league_name"] == "History"
    assert run(db.player_ownership_periods.count_documents({})) == 2, "a dry run changes nothing"
    done = run(bo.backfill_league_ownership(db, league))
    assert done["dry_run"] is False
    owned = {p["player_id"] for p in run(db.player_ownership_periods.find({}).to_list(20))}
    assert owned == {"manual", "p1", "p2"}, "the old backfilled record is replaced and the manual one is kept"
    assert run(db.lineup_status_periods.count_documents({"league_id": league})) == 2
    stamped = run(db.leagues.find_one({"_id": ObjectId(league)}))
    assert stamped["ownership_backfilled_at"] and stamped["ownership_backfill_evidence"] == {"activity_feed": 1, "inferred_baseline": 1}
    rerun = run(bo.backfill_league_ownership(db, league))
    assert rerun["ownership_periods_created"] == 2 and run(db.player_ownership_periods.count_documents({})) == 3, "re-running is idempotent"
    assert run(bo.backfill_league_ownership(db, str(ObjectId())))["error"].endswith("not found")
    results = run(bo.backfill_all_leagues(db, dry_run=True))
    assert [r["league_id"] for r in results] == [league]
