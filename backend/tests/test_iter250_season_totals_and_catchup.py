"""Season totals refresh, missed-game catch-up, and the trade-condition values
that read them. NHL data is faked; nothing here reaches the public API."""
import asyncio
import os
import uuid
from datetime import date, datetime, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from security_http_fixtures import security_db, security_users  # noqa: F401
from services import game_catchup
from services.condition_metrics import live_fantasy_points, season_fantasy_points
from services.season_totals import (
    goalie_stats_from_raw, refresh_official_totals, season_for, skater_stats_from_raw,
)
from services.trade_engine import _metric_value_for_player

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def run(fn):
    """Run `fn(db)` on a fresh event loop with its own motor client."""
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    return asyncio.run(go())


@pytest.fixture
def ids():
    base = 90_000_000 + (uuid.uuid4().int % 1_000_000) * 10
    return [base + i for i in range(4)]            # two skaters, two goalies


@pytest.fixture
def players(security_db, ids):
    docs = [
        {"nhl_id": ids[0], "name": "T250 Skater", "position": "C", "player_type": "skater", "team": "EDM",
         "season": "2025-2026", "games_played": 5, "goals": 1, "assists": 1, "points": 2, "hits": 7},
        {"nhl_id": ids[1], "name": "T250 Skater2", "position": "D", "player_type": "skater", "team": "TOR",
         "season": "2026-2027", "games_played": 0, "goals": 0},
        {"nhl_id": ids[2], "name": "T250 Goalie", "position": "G", "player_type": "goalie", "team": "EDM",
         "season": "2026-2027", "games_played": 0, "wins": 0},
        {"nhl_id": ids[3], "name": "T250 Goalie2", "position": "G", "player_type": "goalie", "team": "TOR",
         "season": "2026-2027", "games_played": 0, "wins": 0},
    ]
    # A refresh also touches players that are not in the fake report (it moves them to the new season and resets their
    # totals), so remember every existing player and put back any that changed: other test files rely on them.
    existing = {p["_id"]: p for p in security_db.players.find({})}
    security_db.players.insert_many(docs)
    try:
        yield {d["nhl_id"]: d for d in docs}
    finally:
        for current in security_db.players.find({"_id": {"$in": list(existing)}}):
            if current != existing[current["_id"]]:
                security_db.players.replace_one({"_id": current["_id"]}, existing[current["_id"]])
        found = [p["_id"] for p in security_db.players.find({"nhl_id": {"$in": ids}}, {"_id": 1})]
        security_db.player_season_stats.delete_many({"player_id": {"$in": [str(i) for i in found]}})
        security_db.players.delete_many({"nhl_id": {"$in": ids}})
        for coll in ("games", "processed_games"):
            security_db[coll].delete_many({"nhl_game_id" if coll == "games" else "_id": {"$gte": 9_000_000_000}})
        security_db.system_state.delete_many({"_id": {"$in": ["game_catchup", "season_totals"]}})
        # the season-turnover step archives every demo player too; remove those rows
        security_db.player_season_stats.delete_many({"synced_at": NOW})


def skater_row(pid, **kw):
    return {"playerId": pid, "gamesPlayed": 20, "goals": 9, "assists": 11, "points": 20, "plusMinus": 3,
            "penaltyMinutes": 8, "ppGoals": 2, "ppPoints": 5, "shGoals": 1, "shPoints": 1,
            "gameWinningGoals": 3, "shots": 60, "faceoffWinPct": 0.5, **kw}


def goalie_row(pid, **kw):
    return {"playerId": pid, "gamesPlayed": 12, "gamesStarted": 11, "wins": 7, "losses": 3, "otLosses": 2,
            "saves": 300, "goalsAgainst": 25, "shotsAgainst": 325, "shutouts": 2, "savePct": 0.923, **kw}


def fetcher(ids, **overrides):
    rows = {
        "skaters": [skater_row(ids[0]), skater_row(ids[1], goals=0, points=11)],
        "goalies": [goalie_row(ids[2]), goalie_row(ids[3], wins=1)],
        "realtime": {ids[0]: {"playerId": ids[0], "hits": 40, "blockedShots": 12}},
        "faceoffs": {ids[0]: {"playerId": ids[0], "totalFaceoffWins": 150}},
    }
    rows.update(overrides)
    return lambda season_id: rows


# ── season totals ────────────────────────────────────────────────────────────
def test_the_season_turns_over_in_july():
    assert season_for(date(2026, 6, 30))["id"] == "20252026"
    assert season_for(date(2026, 7, 1))["id"] == "20262027"
    assert season_for(date(2026, 12, 2))["short"] == "2026-27"


def test_refresh_writes_totals_and_only_stat_fields(security_db, players, ids):
    before = security_db.players.find_one({"nhl_id": ids[0]})
    out = run(lambda db: refresh_official_totals(db, fetcher=fetcher(ids), min_fraction=0, now=NOW))
    assert out["ok"] and out["updated"] == 4
    sk = security_db.players.find_one({"nhl_id": ids[0]})
    assert (sk["goals"], sk["assists"], sk["hits"], sk["blocked_shots"], sk["faceoffs_won"], sk["game_winning_goals"]) == (9, 11, 40, 12, 150, 3)
    assert (sk["_id"], sk["name"], sk["team"], sk["position"]) == (before["_id"], "T250 Skater", "EDM", "C")
    assert sk["stats_source"] == "nhl_official" and sk["season"] == "2026-2027" and sk["stats_updated_at"]
    g = security_db.players.find_one({"nhl_id": ids[2]})
    assert (g["wins"], g["losses"], g["saves"], g["shutouts"], g["overtime_losses"], g["ot_losses"]) == (7, 3, 300, 2, 2, 2)


def test_a_correction_replaces_the_total_instead_of_adding(security_db, players, ids):
    run(lambda db: refresh_official_totals(db, fetcher=fetcher(ids), min_fraction=0, now=NOW))
    fix = {"skaters": [skater_row(ids[0], goals=8, points=19)], "goalies": [], "realtime": None, "faceoffs": None}
    run(lambda db: refresh_official_totals(db, fetcher=lambda s: fix, min_fraction=0, now=NOW))
    sk = security_db.players.find_one({"nhl_id": ids[0]})
    assert sk["goals"] == 8 and sk["points"] == 19


def test_a_report_that_failed_leaves_its_fields_alone(security_db, players, ids):
    run(lambda db: refresh_official_totals(db, fetcher=fetcher(ids, realtime=None, faceoffs=None), min_fraction=0, now=NOW))
    sk = security_db.players.find_one({"nhl_id": ids[0]})
    assert sk["hits"] == 7 and "faceoffs_won" not in sk          # untouched, not zeroed
    assert sk["goals"] == 9


def test_a_thin_response_is_refused_and_nothing_changes(security_db, players, ids):
    thin = {"skaters": [skater_row(ids[0])], "goalies": [], "realtime": None, "faceoffs": None}
    out = run(lambda db: refresh_official_totals(db, fetcher=lambda s: thin, now=NOW))
    assert not out["ok"] and "not writing" in out["error"]
    assert security_db.players.find_one({"nhl_id": ids[0]})["goals"] == 1


def test_a_failed_fetch_is_reported_not_raised(security_db, players, ids):
    def boom(season_id):
        raise RuntimeError("NHL down")
    out = run(lambda db: refresh_official_totals(db, fetcher=boom, now=NOW))
    assert not out["ok"] and "NHL down" in out["error"]
    assert security_db.players.find_one({"nhl_id": ids[0]})["goals"] == 1


def test_players_the_nhl_has_but_we_do_not_are_counted_not_created(security_db, players, ids):
    stranger = 91_999_999
    rows = fetcher(ids)(None)
    rows["skaters"].append(skater_row(stranger))
    out = run(lambda db: refresh_official_totals(db, fetcher=lambda s: rows, min_fraction=0, now=NOW))
    assert out["not_in_our_players"] == 1 and security_db.players.count_documents({"nhl_id": stranger}) == 0


def test_last_seasons_totals_are_archived_when_the_season_turns(security_db, players, ids):
    pid = str(security_db.players.find_one({"nhl_id": ids[0]})["_id"])
    run(lambda db: refresh_official_totals(db, fetcher=fetcher(ids), min_fraction=0, now=NOW))
    old = security_db.player_season_stats.find_one({"player_id": pid, "season": "2025-26"})
    assert old and old["goals"] == 1 and old["hits"] == 7        # what the player held before
    new = security_db.player_season_stats.find_one({"player_id": pid, "season": "2026-27"})
    assert new and new["goals"] == 9 and new["season_type"] == "regular"


def test_faceoff_wins_come_from_total_faceoff_wins():
    assert skater_stats_from_raw({}, {}, {"totalFaceoffWins": 40})["faceoffs_won"] == 40
    assert "faceoffs_won" not in skater_stats_from_raw({}, {}, {"somethingElse": 9})
    assert goalie_stats_from_raw({"otLosses": 4})["overtime_losses"] == 4


def test_real_nhl_rows_parse_into_the_fields_we_store():
    """Rows captured from api.nhle.com (tests/fixtures/nhl_stats_sample.json),
    so the field names are the NHL's, not our guesses."""
    import json
    from pathlib import Path
    from services.season_totals import build_updates, missing_report_fields
    fx = json.loads((Path(__file__).parent / "fixtures" / "nhl_stats_sample.json").read_text())
    rows = {
        "skaters": fx["skater_summary"], "goalies": fx["goalie_summary"],
        "realtime": {r["playerId"]: r for r in fx["skater_realtime"]},
        "faceoffs": {r["playerId"]: r for r in fx["skater_faceoffwins"]},
    }
    assert missing_report_fields(rows) == []
    updates = build_updates(rows)
    first = fx["skater_summary"][0]
    sk = updates[first["playerId"]]
    assert sk["goals"] == first["goals"] and sk["points"] == first["points"] and sk["games_played"] == first["gamesPlayed"]
    assert sk["power_play_points"] == first["ppPoints"] and sk["game_winning_goals"] == first["gameWinningGoals"]
    real = rows["realtime"][first["playerId"]]
    assert sk["hits"] == real["hits"] and sk["blocked_shots"] == real["blockedShots"]
    assert sk["faceoffs_won"] == rows["faceoffs"][first["playerId"]]["totalFaceoffWins"]
    g = fx["goalie_summary"][0]
    gs = updates[g["playerId"]]
    assert (gs["wins"], gs["losses"], gs["saves"], gs["overtime_losses"]) == (g["wins"], g["losses"], g["saves"], g["otLosses"])


# ── trade-condition values ───────────────────────────────────────────────────
SCORING = {"skater_scoring": {"goals": 10, "assists": 1}, "goalie_scoring": {"wins": 4, "saves": 0.5}}


def test_fantasy_points_follow_the_leagues_scoring_not_a_stored_number():
    sk = {"position": "C", "player_type": "skater", "goals": 9, "assists": 11, "games_played": 20, "fantasy_points": 100}
    g = {"position": "G", "player_type": "goalie", "wins": 7, "saves": 300, "games_played": 12, "fantasy_points": 100}
    assert _metric_value_for_player(sk, "fantasy_points", SCORING) == 101       # 9*10 + 11
    assert _metric_value_for_player(g, "fantasy_points", SCORING) == 178        # 7*4 + 300*0.5
    assert season_fantasy_points(sk, None) == 9 * 3 + 11 * 2                    # platform defaults
    assert season_fantasy_points({"fantasy_points": 55}, SCORING) == 55         # no stats: stored value


def test_live_fantasy_points_add_only_games_in_progress():
    sk = {"position": "C", "player_type": "skater", "goals": 1, "games_played": 3, "live_stats": {
        "1": {"game_state": "LIVE", "goals": 2}, "2": {"game_state": "OFF", "goals": 5}, "3": {"game_state": "CRIT", "assists": 3}}}
    assert live_fantasy_points(sk, SCORING) == 10 + 20 + 3         # season 10, live game 20, crit game 3
    assert _metric_value_for_player(sk, "fantasy_points", SCORING) == 10


def test_conditions_see_the_refreshed_total(security_db, players, ids):
    run(lambda db: refresh_official_totals(db, fetcher=fetcher(ids), min_fraction=0, now=NOW))
    sk = security_db.players.find_one({"nhl_id": ids[0]})
    assert _metric_value_for_player(sk, "nhl_goals") == 9
    assert _metric_value_for_player(sk, "nhl_hits") == 40
    assert _metric_value_for_player(sk, "nhl_power_play_points") == 5
    g = security_db.players.find_one({"nhl_id": ids[2]})
    assert _metric_value_for_player(g, "nhl_overtime_losses") == 2
    assert _metric_value_for_player(g, "nhl_goals") == 0


# ── catch-up ─────────────────────────────────────────────────────────────────
GID = 9_000_000_000


def boxscore(ids, goals=1):
    return {"playerByGameStats": {
        "homeTeam": {"forwards": [{"playerId": ids[0], "name": {"default": "T250 Skater"}, "goals": goals, "assists": 0, "sog": 3}],
                     "defense": [], "goalies": [{"playerId": ids[2], "name": {"default": "T250 Goalie"}, "saves": 20, "shotsAgainst": 22, "decision": "W"}]},
        "awayTeam": {"forwards": [], "defense": [], "goalies": []}},
        "homeTeam": {"abbrev": "EDM", "score": 3}, "awayTeam": {"abbrev": "TOR", "score": 2}}


def game(offset, state="OFF", gtype=2):
    return {"id": GID + offset, "gameType": gtype, "gameState": state, "season": 20262027,
            "homeTeam": {"abbrev": "EDM", "score": 3}, "awayTeam": {"abbrev": "TOR", "score": 2}}


class Fake:
    def __init__(self, ids, schedule, fail=()):
        self.ids, self.schedule, self.fail, self.calls, self.days = ids, schedule, set(fail), [], []

    def sched(self, d):
        self.days.append(d)
        return {"games": self.schedule.get(d, [])}

    def box(self, gid):
        self.calls.append(gid)
        if gid in self.fail:
            raise RuntimeError("boxscore down")
        return boxscore(self.ids)


TODAY = date(2026, 12, 4)


def cu(f, **kw):
    return run(lambda db: game_catchup.catch_up(
        db, schedule_fn=f.sched, boxscore_fn=f.box, today=TODAY, pause=0, now=NOW, **kw))


def seed_cursor(security_db, through):
    security_db.system_state.update_one({"_id": "game_catchup"}, {"$set": {"through": through}}, upsert=True)


def test_catch_up_records_the_games_that_were_missed(security_db, players, ids):
    seed_cursor(security_db, "2026-12-01")
    f = Fake(ids, {"2026-12-02": [game(1), game(2)], "2026-12-03": [game(3)]})
    out = cu(f)
    assert out["games"] == 3 and out["through"] == "2026-12-03" and out["caught_up"]
    p = security_db.players.find_one({"nhl_id": ids[0]})
    assert p["live_stats"][str(GID + 1)]["goals"] == 1
    assert security_db.players.find_one({"nhl_id": ids[2]})["live_stats"][str(GID + 3)]["wins"] == 1
    g = security_db.games.find_one({"nhl_game_id": GID + 2})
    assert g["date"] == "2026-12-02" and g["home_team_abbr"] == "EDM"          # matchup scoring reads this date
    assert security_db.processed_games.count_documents({"_id": {"$in": [GID + 1, GID + 2, GID + 3]}}) == 3
    assert security_db.system_state.find_one({"_id": "game_catchup"})["through"] == "2026-12-03"


def test_running_again_changes_nothing_and_asks_the_nhl_for_nothing(security_db, players, ids):
    seed_cursor(security_db, "2026-12-01")
    cu(Fake(ids, {"2026-12-02": [game(1)], "2026-12-03": []}))
    f = Fake(ids, {"2026-12-02": [game(1)]})
    out = cu(f)
    assert out["caught_up"] and out["games"] == 0 and f.calls == [] and f.days == []
    # even with the cursor rewound, recorded games are not fetched again
    seed_cursor(security_db, "2026-12-01")
    f2 = Fake(ids, {"2026-12-02": [game(1)]})
    assert cu(f2)["games"] == 0 and f2.calls == []


def test_games_the_live_worker_already_recorded_are_not_fetched(security_db, players, ids):
    seed_cursor(security_db, "2026-12-02")
    run(lambda db: game_catchup.record_game(db, game(7), "2026-12-03", [], NOW))
    f = Fake(ids, {"2026-12-03": [game(7)]})
    assert cu(f)["games"] == 0 and f.calls == []


def test_unfinished_and_preseason_games_are_skipped(security_db, players, ids):
    seed_cursor(security_db, "2026-12-01")
    f = Fake(ids, {"2026-12-02": [game(1, state="LIVE"), game(2, state="FUT"), game(3, gtype=1), game(4, gtype=3)]})
    out = cu(f)
    assert f.calls == [GID + 4] and out["games"] == 1        # only the finished playoff game


def test_a_failing_game_holds_the_cursor_then_gives_up_after_five_tries(security_db, players, ids):
    seed_cursor(security_db, "2026-12-01")
    f = Fake(ids, {"2026-12-02": [game(1), game(2)], "2026-12-03": [game(3)]}, fail=[GID + 1])
    out = cu(f)
    assert out["through"] == "2026-12-01" and out["failed"][0]["attempts"] == 1 and not out["caught_up"]
    assert security_db.processed_games.find_one({"_id": GID + 2})["state"] == "final"   # the good game was kept
    for _ in range(3):
        cu(f)
    out = cu(f)                                               # fifth attempt: marked failed, day passes
    assert security_db.processed_games.find_one({"_id": GID + 1})["state"] == "failed"
    assert out["through"] == "2026-12-03" and out["caught_up"]
    assert GID + 2 not in f.calls[-2:]                        # finished games are not re-fetched meanwhile


def test_a_long_gap_is_worked_off_a_few_days_at_a_time(security_db, players, ids):
    seed_cursor(security_db, "2026-11-20")
    f = Fake(ids, {})
    first = cu(f, max_days=5)
    assert first["days"] == 5 and first["through"] == "2026-11-25" and not first["caught_up"]
    second = cu(f, max_days=20)
    assert second["through"] == "2026-12-03" and second["caught_up"]
    assert f.days[:2] == ["2026-11-21", "2026-11-22"] and len(f.days) == 13   # each day asked for exactly once


def test_a_schedule_outage_does_not_move_the_cursor(security_db, players, ids):
    seed_cursor(security_db, "2026-12-01")
    f = Fake(ids, {})
    f.sched = lambda d: (_ for _ in ()).throw(RuntimeError("schedule down"))
    out = cu(f)
    assert out["through"] == "2026-12-01" and not out["caught_up"]
    assert security_db.system_state.find_one({"_id": "game_catchup"})["through"] == "2026-12-01"


# ── admin endpoints ──────────────────────────────────────────────────────────
@pytest.mark.parametrize("method,path", [
    ("post", "/api/admin/season-totals/refresh"),
    ("post", "/api/admin/game-catchup/run"),
    ("get", "/api/admin/stats-status"),
])
def test_stats_admin_endpoints_are_site_admin_only(method, path, security_users):
    import requests
    from security_http_fixtures import API_URL
    anon = getattr(requests, method)(f"{API_URL}{path}", timeout=20)
    assert anon.status_code in (401, 403)
    user = security_users()
    r = getattr(requests, method)(f"{API_URL}{path}", headers=user["headers"], timeout=20)
    assert r.status_code == 403


# ── NHL renames a field ──────────────────────────────────────────────────────
def test_a_renamed_nhl_field_keeps_the_stored_value_and_is_reported(security_db, players, ids):
    renamed = fetcher(ids, realtime={ids[0]: {"playerId": ids[0], "hitsTotal": 40, "blockedShots": 12}},
                      faceoffs={ids[0]: {"playerId": ids[0], "somethingElse": 150}})
    out = run(lambda db: refresh_official_totals(db, fetcher=renamed, min_fraction=0, now=NOW))
    sk = security_db.players.find_one({"nhl_id": ids[0]})
    assert sk["hits"] == 7                       # kept, not overwritten with 0
    assert sk["blocked_shots"] == 12             # the field that was still there is written
    assert "faceoffs_won" not in sk
    assert out["missing_fields"] == ["realtime.hits", "faceoffwins.totalFaceoffWins"]
    assert security_db.system_state.find_one({"_id": "season_totals"})["latest"]["missing_fields"]


def test_nothing_is_reported_when_the_fields_are_present(security_db, players, ids):
    out = run(lambda db: refresh_official_totals(db, fetcher=fetcher(ids), min_fraction=0, now=NOW))
    assert out["missing_fields"] == []


def test_a_player_with_no_row_this_season_is_reset_not_left_on_last_seasons_totals(security_db, players, ids):
    # written by this job last season, and the NHL has no 2026-27 row for them yet
    security_db.players.update_one({"nhl_id": ids[1]}, {"$set": {
        "season": "2025-2026", "stats_source": "nhl_official", "goals": 31, "points": 60, "games_played": 80}})
    security_db.players.update_one({"nhl_id": ids[3]}, {"$set": {
        "season": "2025-2026", "stats_source": "nhl_official", "wins": 25, "saves": 900, "games_played": 40}})
    # a seed-only row (never written by this job) is left alone
    security_db.players.update_one({"nhl_id": ids[0]}, {"$set": {"season": "2025-2026", "goals": 5}})
    only_skater0 = {"skaters": [skater_row(ids[2])], "goalies": [goalie_row(ids[2])], "realtime": None, "faceoffs": None}
    out = run(lambda db: refresh_official_totals(db, fetcher=lambda s: only_skater0, min_fraction=0, now=NOW))
    sk = security_db.players.find_one({"nhl_id": ids[1]})
    assert (sk["goals"], sk["points"], sk["games_played"], sk["season"]) == (0, 0, 0, "2026-2027")
    g = security_db.players.find_one({"nhl_id": ids[3]})
    assert (g["wins"], g["saves"], g["games_played"], g["season"]) == (0, 0, 0, "2026-2027")
    assert "goals" not in g or g.get("goals", 0) == 0 and "hits" not in g       # no skater stats added to a goalie
    assert security_db.players.find_one({"nhl_id": ids[0]})["goals"] == 5        # seed-only row untouched
    assert out["reset_to_zero"] >= 2


def test_a_game_still_being_played_holds_its_day_open_until_it_finishes(security_db, players, ids):
    seed_cursor(security_db, "2026-12-02")
    f = Fake(ids, {"2026-12-03": [game(1), game(2, state="LIVE")]})
    out = cu(f)                                   # TODAY is 12-04, so 12-03 is yesterday
    assert out["through"] == "2026-12-02" and not out["caught_up"]
    assert out["waiting_on"] == [{"game_id": GID + 2, "date": "2026-12-03", "state": "LIVE"}]
    assert out["games"] == 1                      # the finished game was still recorded
    f2 = Fake(ids, {"2026-12-03": [game(1), game(2)]})        # now it has finished
    out = cu(f2)
    assert out["through"] == "2026-12-03" and out["caught_up"] and f2.calls == [GID + 2]


def test_postponed_and_long_unfinished_games_do_not_block_the_cursor(security_db, players, ids):
    seed_cursor(security_db, "2026-11-28")
    postponed = {**game(1, state="FUT"), "gameScheduleState": "PPD"}
    f = Fake(ids, {"2026-11-29": [game(2, state="LIVE")], "2026-12-03": [postponed]})   # 5 days old / postponed
    out = cu(f)
    assert out["through"] == "2026-12-03" and out["caught_up"] and out["waiting_on"] == []


def test_stats_warnings_say_what_needs_attention():
    from routes.admin import stats_warnings
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    good = {"latest": {"ok": True, "ran_at": "2026-12-04T06:00:00+00:00", "missing_fields": []}}
    assert stats_warnings(good, {"through": "2026-12-03"}, 0, now) == []
    stale = {"latest": {"ok": True, "ran_at": "2026-12-01T06:00:00+00:00", "missing_fields": []}}
    assert "36 hours" in stats_warnings(stale, {"through": "2026-12-03"}, 0, now)[0]
    bad = {"latest": {"ok": False, "error": "NHL down", "ran_at": "2026-12-04T06:00:00+00:00"}}
    assert "NHL down" in stats_warnings(bad, {}, 0, now)[0]
    renamed = {"latest": {"ok": True, "ran_at": "2026-12-04T06:00:00+00:00", "missing_fields": ["realtime.hits"]}}
    assert "realtime.hits" in stats_warnings(renamed, {}, 0, now)[0]
    assert any("behind" in w for w in stats_warnings(good, {"through": "2026-11-20"}, 0, now))
    assert any("2 game" in w for w in stats_warnings(good, {}, 2, now))
    assert any("never refreshed" in w for w in stats_warnings({}, {}, 0, now))
    july = datetime(2026, 7, 15, tzinfo=timezone.utc)
    assert stats_warnings({}, {"through": "2026-04-20"}, 0, july) == []        # offseason: no staleness noise


# ── one replica at a time, stat corrections, long backfill ───────────────────
from datetime import timedelta
from services import worker_lease


def test_only_one_replica_gets_the_lease(security_db):
    name = f"t250-{uuid.uuid4().hex[:8]}"

    async def go(db):
        got = await asyncio.gather(*[worker_lease.acquire(db, name, ttl_sec=60, owner=f"r{i}", now=NOW) for i in range(6)])
        assert sorted(got) == [False] * 5 + [True]
        winner = f"r{got.index(True)}"
        other = "r0" if winner != "r0" else "r1"
        assert not await worker_lease.acquire(db, name, ttl_sec=60, owner=other, now=NOW + timedelta(seconds=30))
        await worker_lease.release(db, name, owner=other, now=NOW)                  # not the holder: no effect
        assert not await worker_lease.acquire(db, name, ttl_sec=60, owner=other, now=NOW + timedelta(seconds=30))
        assert await worker_lease.acquire(db, name, ttl_sec=60, owner=other, now=NOW + timedelta(seconds=61))   # holder died: expired
    try:
        run(go)
    finally:
        security_db.worker_leases.delete_one({"_id": name})


def test_a_finished_job_is_not_run_again_inside_its_interval(security_db):
    name = f"t250-{uuid.uuid4().hex[:8]}"

    async def go(db):
        assert await worker_lease.acquire(db, name, ttl_sec=60, min_gap_sec=300, owner="a", now=NOW)
        await worker_lease.release(db, name, owner="a", now=NOW + timedelta(seconds=5))
        later = NOW + timedelta(seconds=100)
        assert not await worker_lease.acquire(db, name, ttl_sec=60, min_gap_sec=300, owner="b", now=later)
        assert not await worker_lease.acquire(db, name, ttl_sec=60, min_gap_sec=300, owner="a", now=later)
        assert await worker_lease.acquire(db, name, ttl_sec=60, min_gap_sec=0, owner="a", now=later)   # backfill: carry on at once
        await worker_lease.release(db, name, owner="a", now=later)
        assert await worker_lease.acquire(db, name, ttl_sec=60, min_gap_sec=300, owner="b", now=NOW + timedelta(seconds=400))
    try:
        run(go)
    finally:
        security_db.worker_leases.delete_one({"_id": name})


def test_held_runs_the_job_only_for_the_winner(security_db):
    name = f"t250-{uuid.uuid4().hex[:8]}"
    ran = []

    async def go(db):
        async with worker_lease.held(db, name, ttl_sec=60, min_gap_sec=60) as ok:
            ran.append(ok)
            async with worker_lease.held(db, name, ttl_sec=60) as inner:
                ran.append(inner)
        async with worker_lease.held(db, name, ttl_sec=60, min_gap_sec=60) as again:
            ran.append(again)                                  # just finished, inside its gap
    try:
        run(go)
    finally:
        security_db.worker_leases.delete_one({"_id": name})
    assert ran == [True, False, False]


class Corrected(Fake):
    """A box score whose numbers can change between reads."""
    goals = 1

    def box(self, gid):
        self.calls.append(gid)
        return boxscore(self.ids, goals=self.goals)


def recheck(f, hours_later, **kw):
    return run(lambda db: game_catchup.recheck_recent(
        db, boxscore_fn=f.box, today=TODAY, pause=0, now=NOW + timedelta(hours=hours_later), **kw))


def test_a_scoring_correction_after_the_game_reaches_the_player(security_db, players, ids):
    seed_cursor(security_db, "2026-12-02")
    f = Corrected(ids, {"2026-12-03": [game(1)]})
    cu(f)
    assert security_db.players.find_one({"nhl_id": ids[0]})["live_stats"][str(GID + 1)]["goals"] == 1
    assert recheck(f, 1)["games_checked"] == 0                         # read an hour ago: too soon
    f.goals = 2                                                        # the NHL credits a second goal
    out = recheck(f, 7)
    assert out["games_checked"] == 1 and out["games_corrected"] == 1 and out["players_corrected"] == 1
    p = security_db.players.find_one({"nhl_id": ids[0]})
    assert p["live_stats"][str(GID + 1)]["goals"] == 2 and p["live_stats"][str(GID + 1)]["game_state"] == "OFF"
    again = recheck(f, 14)
    assert again["games_checked"] == 1 and again["games_corrected"] == 0       # nothing changed: nothing written
    assert security_db.processed_games.find_one({"_id": GID + 1})["rechecks"] == 2


def test_a_game_is_not_re_read_forever_or_when_it_is_old(security_db, players, ids):
    seed_cursor(security_db, "2026-12-02")
    f = Corrected(ids, {"2026-12-03": [game(1)]})
    cu(f)
    for n in range(1, 8):
        recheck(f, 7 * n)
    assert security_db.processed_games.find_one({"_id": GID + 1})["rechecks"] == game_catchup.MAX_RECHECKS
    run(lambda db: game_catchup.record_game(db, game(9), "2026-11-20", [], NOW - timedelta(days=30)))
    f2 = Corrected(ids, {})
    assert recheck(f2, 24)["games_checked"] == 0 and f2.calls == []             # a two-week-old game is left alone


def test_a_failed_recheck_does_not_stop_the_others(security_db, players, ids):
    seed_cursor(security_db, "2026-12-02")
    cu(Corrected(ids, {"2026-12-03": [game(1), game(2)]}))
    f = Corrected(ids, {})
    f.goals = 3
    real = f.box

    def flaky(gid):
        if gid == GID + 1:
            raise RuntimeError("NHL down")
        return real(gid)
    f.box = flaky
    out = recheck(f, 8)
    assert out["failed"] == 1 and out["games_corrected"] == 1
    assert security_db.processed_games.find_one({"_id": GID + 1}).get("rechecks") is None


def test_a_long_gap_is_worked_off_with_all_games_fetched_a_few_at_a_time(security_db, players, ids):
    seed_cursor(security_db, "2026-11-30")
    days = {"2026-12-01": [game(i) for i in range(10, 20)], "2026-12-02": [game(i) for i in range(20, 30)],
            "2026-12-03": [game(i) for i in range(30, 40)]}
    f = Fake(ids, days, fail={GID + 25})
    out = cu(f)
    assert out["through"] == "2026-12-01" and out["games"] == 10 + 9 and len(out["failed"]) == 1   # holds at the bad game
    assert sorted(f.calls) == sorted(GID + i for i in range(10, 30))
    f2 = Fake(ids, days)
    out = cu(f2)
    assert out["caught_up"] and out["through"] == "2026-12-03"
    assert sorted(f2.calls) == sorted([GID + 25] + [GID + i for i in range(30, 40)])   # only what is missing


def test_ownership_dates_from_mongo_compare_with_game_dates():
    from live_scoring_worker import _as_utc
    naive = datetime(2026, 12, 1, 12, 0)                    # what Mongo returns
    game_day = datetime(2026, 12, 2, tzinfo=timezone.utc)
    assert _as_utc(naive) <= game_day
    assert _as_utc(None) is None and _as_utc(game_day) is game_day


# ── closing a week ───────────────────────────────────────────────────────────
from services.week_readiness import week_blockers

LEAGUE = {"season_start_date": "2026-11-23", "matchup_length_days": 7}        # week 1: Nov 23 to Nov 29


def blockers(week=1, now=None):
    return run(lambda db: week_blockers(db, LEAGUE, week, now or datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)))


@pytest.fixture
def clean_feed(security_db):
    """Own the catch-up cursor and ledger rows for the week; restore afterwards."""
    prior = security_db.system_state.find_one({"_id": "game_catchup"})
    yield
    security_db.games.delete_many({"nhl_game_id": {"$gte": GID}})
    security_db.processed_games.delete_many({"_id": {"$gte": GID}})
    if prior:
        security_db.system_state.replace_one({"_id": "game_catchup"}, prior, upsert=True)
    else:
        security_db.system_state.delete_one({"_id": "game_catchup"})


def test_a_week_still_being_played_cannot_be_closed():
    assert "runs through 2026-11-29" in blockers(now=datetime(2026, 11, 29, 20, 0, tzinfo=timezone.utc))[0]
    assert blockers(week=2, now=datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc))[0].startswith("Week 2 runs through 2026-12-06")
    assert run(lambda db: week_blockers(db, {}, 1)) == []                      # no dates to judge: always ready


def test_a_week_waits_for_results_and_unfinished_games(security_db, clean_feed):
    assert blockers() == []                                                    # no stats feed here: nothing to wait for
    seed_cursor(security_db, "2026-11-27")
    assert "still being collected" in blockers()[0]
    seed_cursor(security_db, "2026-11-29")
    run(lambda db: game_catchup.record_game(db, game(1), "2026-11-29", [], NOW))
    run(lambda db: db.games.insert_one({"nhl_game_id": GID + 2, "date": "2026-11-28", "state": "LIVE"}))
    msgs = blockers(now=datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc))
    assert len(msgs) == 1 and "not finished" in msgs[0]
    security_db.games.delete_one({"nhl_game_id": GID + 2})
    # Corrections still to come do not hold the week: they re-score it afterwards.
    assert blockers(now=datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)) == []


def test_simulate_week_refuses_a_week_that_is_not_ready():
    src = open(os.path.join(os.path.dirname(__file__), "..", "routes", "matchups.py")).read()
    body = src[src.index("async def simulate_week"):]
    assert body.index("week_blockers(db, league, input.week)") < body.index('"status": "completed"')
    assert "status_code=409" in body[body.index("week_blockers"):body.index("week_blockers") + 300]


# ── one source for season fantasy points ─────────────────────────────────────
def test_stored_fantasy_points_are_ignored_when_stats_exist():
    from services.condition_metrics import season_fantasy_points, stat_view
    p = {"position": "C", "fantasy_points": 100, "goals": 10, "assists": 10, "games_played": 20}
    assert season_fantasy_points(stat_view(p), None) == 50.0                   # 10 x 3 + 10 x 2, default scoring
    only_nested = {"position": "C", "fantasy_points": 100, "season_stats": {"goals": 4, "games_played": 5}}
    assert season_fantasy_points(stat_view(only_nested), None) == 12.0         # stats read from season_stats
    assert season_fantasy_points(stat_view({"position": "C", "fantasy_points": 77}), None) == 77   # no stats: stored value


def test_points_follow_the_leagues_own_scoring(security_db):
    from services.condition_metrics import season_points_in_league
    lid = f"t250-{uuid.uuid4().hex[:8]}"
    security_db.scoring_configs.insert_one({"league_id": lid, "skater_scoring": {"goals": 10, "assists": 1}})
    p = {"position": "C", "fantasy_points": 100, "goals": 3, "assists": 2, "games_played": 5}
    try:
        assert run(lambda db: season_points_in_league(db, p, lid)) == 32.0
        assert run(lambda db: season_points_in_league(db, p, None)) == 13.0     # platform default
    finally:
        security_db.scoring_configs.delete_one({"league_id": lid})


def test_cap_hits_and_contracts_size_from_stats_not_the_stored_value():
    from routes.waivers import _synth_player_cap_hit
    stale = {"position": "G", "player_type": "goalie", "fantasy_points": 400, "wins": 0, "saves": 0, "games_played": 0}
    assert _synth_player_cap_hit(stale) == 9_500_000                           # no stats yet: stored value stands
    real = {**stale, "wins": 2, "saves": 100, "games_played": 5}               # 2 x 5 + 100 x 0.2 = 30 points
    assert _synth_player_cap_hit(real) == 1_200_000
