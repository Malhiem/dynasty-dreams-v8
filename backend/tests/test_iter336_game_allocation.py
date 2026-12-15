"""Game-by-game scoring credit: a team scores a game only if it owned the player, and had him in an active slot, at puck drop."""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from utils import game_allocation as ga

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)
START, END = T0, T0 + 7 * DAY
LID, TEAM, OTHER = "5f0000000000000000000001", "team-a", "team-b"


def run(scenario):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"alloc_{uuid.uuid4().hex[:10]}"]
        try:
            return await scenario(db)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(go())


async def skater(db, live=None, **fields):
    return str((await db.players.insert_one({"name": "S", "position": "C", "live_stats": live or {}, **fields})).inserted_id)


async def owned(db, pid, team=TEAM, acquired=T0 - DAY, released=None):
    await db.player_ownership_periods.insert_one({"player_id": pid, "team_id": team, "league_id": LID, "acquired_at": acquired, "released_at": released})


async def slot(db, pid, position, started, ended=None, team=TEAM):
    await db.lineup_status_periods.insert_one({"player_id": pid, "team_id": team, "league_id": LID, "position": position,
                                               "started_at": started, "ended_at": ended})


async def game(db, gid, start):
    await db.games.insert_one({"nhl_game_id": gid, "start_time": start})


# ---------------------------------------------------------------- the per-game arithmetic

def test_game_points_use_the_leagues_weights_and_fall_back_to_the_defaults():
    live = {"goals": 2, "assists": 1, "shots": 4, "saves": 20, "wins": 1, "goals_against": 2}
    assert ga.calc_game_fpts_from_live(live, False, {"skater_scoring": {"goals": 10, "assists": 1}}) == 21
    assert ga.calc_game_fpts_from_live(live, True, {"goalie_scoring": {"wins": 5, "saves": 0.2, "goals_against": -1}}) == 7.0
    assert ga.calc_game_fpts_from_live({"goals": 1}, False) == round(ga.DEFAULT_SKATER_SCORING.get("goals", 0), 2)
    assert ga.calc_game_fpts_from_live({"wins": 1}, True) == round(ga.DEFAULT_GOALIE_SCORING.get("wins", 0), 2)
    assert ga.calc_game_fpts_from_live({}, False) == 0


def test_a_game_log_scores_skaters_with_renamed_stats_and_gives_goalies_nothing():
    log = {"goals": 1, "assists": 2, "pim": 2, "sog": 3, "ppg": 1}
    weights = {"skater_scoring": {"goals": 3, "assists": 2, "penalty_minutes": -0.5, "shots": 0.5}}
    assert ga.calc_game_fpts_from_game_log(log, False, weights) == 3 + 4 - 1 + 1.5
    assert ga.calc_game_fpts_from_game_log(log, True, weights) == 0.0
    assert ga.calc_game_fpts_from_game_log({}, False) == 0


def test_category_totals_for_a_game_come_from_live_stats_or_a_game_log():
    live = {"goals": 1, "assists": 2, "shots": 5, "wins": 1, "saves": 30}
    assert ga.calc_game_roto_stats_from_live(live, False)["points"] == 3
    assert ga.calc_game_roto_stats_from_live(live, True) == {"wins": 1, "losses": 0, "saves": 30, "goals_against": 0, "shutouts": 0, "overtime_losses": 0}
    log = {"goals": 2, "assists": 1, "pim": 4, "ppg": 1, "shg": 1, "sog": 6}
    assert ga.calc_game_roto_stats_from_game_log(log, False) == {"goals": 2, "assists": 1, "points": 3, "plus_minus": 0, "penalty_minutes": 4,
                                                                 "power_play_goals": 1, "short_handed_goals": 1, "shots": 6}
    assert ga.calc_game_roto_stats_from_game_log(log, True) == {}


# ---------------------------------------------------------------- dates

def test_game_dates_come_from_the_start_time_the_puck_drop_or_just_the_day():
    async def scenario(db):
        await db.games.insert_many([
            {"nhl_game_id": 1, "start_time": datetime(2026, 11, 2, 19, 0)},                  # naive datetime is read as UTC
            {"nhl_game_id": 2, "puck_drop": "2026-11-03T19:30:00Z"},
            {"nhl_game_id": 3, "start_time": "2026-11-04T19:00:00"},
            {"nhl_game_id": 4, "date": "2026-11-05T00:00:00"},
            {"nhl_game_id": 5, "date": "never"},
        ])
        dates = await ga._build_game_date_map(db, [1, 2, 3, 4, 5, 6])
        assert dates[1] == datetime(2026, 11, 2, 19, tzinfo=timezone.utc) and dates[2].hour == 19 and dates[2].minute == 30
        assert dates[3].tzinfo is not None and dates[4] == datetime(2026, 11, 5, tzinfo=timezone.utc)
        assert 5 not in dates and 6 not in dates
        assert await ga._build_game_date_map(db, []) == {}
    run(scenario)


def test_dates_are_read_from_datetimes_iso_strings_and_plain_days_and_rejected_otherwise():
    assert ga._parse_game_date(datetime(2026, 11, 2)).tzinfo is not None
    assert ga._parse_game_date(datetime(2026, 11, 2, tzinfo=timezone(timedelta(hours=-5)))).utcoffset() == timedelta(hours=-5)
    assert ga._parse_game_date("2026-11-02T10:00:00Z") == datetime(2026, 11, 2, 10, tzinfo=timezone.utc)
    assert ga._parse_game_date("2026-11-02") == datetime(2026, 11, 2, tzinfo=timezone.utc)
    assert ga._parse_game_date("2026-11-02Tgarbage") == datetime(2026, 11, 2, tzinfo=timezone.utc)
    assert ga._parse_game_date("garbage") is None and ga._parse_game_date(None) is None and ga._parse_game_date("") is None
    assert ga._normalize_dt(None) is None


# ---------------------------------------------------------------- ownership and slots at puck drop

def test_a_game_counts_only_for_the_team_that_owned_the_player_in_an_active_slot_at_puck_drop():
    async def scenario(db):
        pid = await skater(db, live={"1": {"goals": 1}, "2": {"goals": 1}, "3": {"goals": 1}, "4": {"goals": 1}, "5": {"goals": 1}, "x": {"goals": 9}})
        for gid, day in ((1, 1), (2, 2), (3, 3), (4, 4), (5, 5)):
            await game(db, gid, T0 + day * DAY + timedelta(hours=19))
        await owned(db, pid, released=T0 + 3 * DAY)                    # on the team for games 1-2 (the player leaves on day 3)
        await owned(db, pid, team=OTHER, acquired=T0 + 3 * DAY)        # then on another team
        await slot(db, pid, "forward", T0 - DAY, T0 + 1.5 * DAY)       # active for game 1
        await slot(db, pid, "bench", T0 + 1.5 * DAY, T0 + 2.5 * DAY)   # benched for game 2
        mine = await ga.allocate_team_period_fpts(db, TEAM, LID, START, END)
        theirs = await ga.allocate_team_period_fpts(db, OTHER, LID, START, END)
        assert (mine["game_count"], mine["player_breakdown"][pid]["games"]) == (1, 1), "only game 1: game 2 was benched, the rest are not theirs"
        assert theirs["game_count"] == 3, "games 3, 4 and 5 (no lineup record means active)"
        assert mine["total_fpts"] + theirs["total_fpts"] == pytest.approx(4 * ga.calc_game_fpts_from_live({"goals": 1}, False))
        roto = await ga.allocate_team_period_roto_stats(db, TEAM, LID, START, END, ["goals", "assists"])
        assert roto == {"goals": 1, "assists": 0}
    run(scenario)


def test_games_outside_the_period_or_with_no_date_are_not_counted_and_updated_at_is_the_fallback_date():
    async def scenario(db):
        pid = await skater(db, live={"1": {"goals": 1}, "2": {"goals": 1}, "3": {"goals": 1, "updated_at": (T0 + 2 * DAY).isoformat()}, "4": {"goals": 1}})
        await game(db, 1, T0 - DAY)                 # before the period
        await game(db, 2, END)                      # the period end is exclusive
        await owned(db, pid)                        # game 3 has no games row: its updated_at stands in. Game 4 has neither
        result = await ga.allocate_team_period_fpts(db, TEAM, LID, START, END)
        assert result["game_count"] == 1
        assert (await ga.allocate_team_period_roto_stats(db, TEAM, LID, START, END, ["goals"])) == {"goals": 1}
    run(scenario)


def test_a_goalie_is_scored_on_goalie_stats():
    async def scenario(db):
        pid = await skater(db, position="G", player_type="goalie", live={"1": {"wins": 1, "saves": 30, "goals_against": 2}})
        await game(db, 1, T0 + DAY)
        await owned(db, pid)
        result = await ga.allocate_team_period_fpts(db, TEAM, LID, START, END)
        assert result["total_fpts"] == ga.calc_game_fpts_from_live({"wins": 1, "saves": 30, "goals_against": 2}, True)
        assert await ga.allocate_team_period_roto_stats(db, TEAM, LID, START, END, ["wins", "saves", "goals"]) == {"wins": 1, "saves": 30, "goals": 0}
    run(scenario)


def test_players_without_live_stats_are_scored_from_their_game_logs():
    async def scenario(db):
        pid = await skater(db)
        goalie = await skater(db, position="G")
        for p in (pid, goalie):
            await owned(db, p)
            await db.player_game_logs.insert_many([{"player_id": p, "date": "2026-11-02", "goals": 2, "assists": 1, "sog": 3},
                                                   {"player_id": p, "date": "2026-11-20", "goals": 5},       # outside the period
                                                   {"player_id": p, "date": None}])
        await slot(db, pid, "bench", T0 - DAY)
        await slot(db, goalie, "goalie", T0 - DAY)
        result = await ga.allocate_team_period_fpts(db, TEAM, LID, START, END)
        assert result["game_count"] == 1 and goalie in result["player_breakdown"] and pid not in result["player_breakdown"]
        assert result["player_breakdown"][goalie]["fpts"] == 0.0, "a goalie's game log carries no goalie stats"
        await db.lineup_status_periods.delete_many({"player_id": pid})
        again = await ga.allocate_team_period_fpts(db, TEAM, LID, START, END)
        assert again["player_breakdown"][pid]["games"] == 1 and again["game_count"] == 2
        roto = await ga.allocate_team_period_roto_stats(db, TEAM, LID, START, END, ["goals", "points", "shots"])
        assert roto == {"goals": 2, "points": 3, "shots": 3}
    run(scenario)


def test_a_team_with_no_ownership_record_is_uncertain_until_the_league_has_been_back_filled():
    async def scenario(db):
        from bson import ObjectId
        lid = str((await db.leagues.insert_one({"name": "L"})).inserted_id)
        fpts = await ga.allocate_team_period_fpts(db, TEAM, lid, START, END)
        assert fpts == {"total_fpts": 0.0, "game_count": 0, "player_breakdown": {}, "uncertain": True, "needs_backfill": True}
        roto = await ga.allocate_team_period_roto_stats(db, TEAM, lid, START, END, ["goals"])
        assert roto == {"goals": 0, "uncertain": True, "needs_backfill": True}
        await db.leagues.update_one({"_id": ObjectId(lid)}, {"$set": {"ownership_backfilled_at": T0}})
        assert (await ga.allocate_team_period_fpts(db, TEAM, lid, START, END))["uncertain"] is False
        assert (await ga.allocate_team_period_roto_stats(db, TEAM, lid, START, END, ["goals"])) == {"goals": 0, "uncertain": False}
    run(scenario)


def test_the_old_fallbacks_sum_whole_season_stats(monkeypatch):
    async def scenario(db):
        import server
        monkeypatch.setattr(server, "calculate_fantasy_points", lambda player, config: player.get("goals", 0) * 3, raising=False)
        a, b = await skater(db, goals=4, assists=1), await skater(db, goals=1, assists=2)
        assert await ga._fallback_aggregate_scoring(db, TEAM, [a, b, "bad-id"], None) == {"total_fpts": 15.0, "game_count": 0, "player_breakdown": {}}
        assert await ga._fallback_aggregate_roto(db, [a, b, "bad-id"], ["goals", "assists"]) == {"goals": 5, "assists": 3}
    run(scenario)
