"""Projected vs actual for a closed week: points per game x expected games, goalies skip the
second game of a back-to-back, and injured or suspended players are projected for nothing."""
import asyncio
import os
from datetime import date, datetime, timezone

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

from services.week_projection import (blended_points_per_game, expected_games, is_day_to_day, previous_season_label,
                                      project_player, unavailable_reason, verdict, week_projection)

D = lambda n: date(2026, 11, n)


def test_skaters_play_every_game():
    assert expected_games([D(10), D(11), D(13), D(14)], goalie=False) == (4, 0)


def test_goalie_back_to_back_counts_once():
    assert expected_games([D(10), D(11), D(13), D(14)], goalie=True) == (2, 2)
    assert expected_games([D(10), D(11), D(13), D(15)], goalie=True) == (3, 1)


def test_goalie_three_in_a_row_plays_first_and_third():
    assert expected_games([D(10), D(11), D(12)], goalie=True) == (2, 1)


def test_injured_and_suspended_players_are_not_expected():
    assert unavailable_reason({"injury_status": "IR"}) == "injured"
    assert unavailable_reason({"injury_status": "IR-LT"}) == "injured"
    assert unavailable_reason({"injury_status": "Suspended"}) == "suspended"
    assert unavailable_reason({"injury_status": "DTD"}) is None
    assert unavailable_reason({"injury_status": "Healthy"}) is None


def test_day_to_day_is_hurt_but_not_out():
    for status in ("DTD", "Day-to-Day", "Questionable"):
        assert is_day_to_day({"injury_status": status}) and unavailable_reason({"injury_status": status}) is None
    assert not is_day_to_day({"injury_status": "IR"}) and not is_day_to_day({"injury_status": "Healthy"})


def test_day_to_day_player_is_projected_for_half_the_games():
    games = [{"home_team_abbr": "TOR", "away_team_abbr": "BOS", "date": f"2026-11-{d}"} for d in (10, 12, 13, 15)]
    skater = {"_id": ObjectId(), "position": "C", "team": "TOR", "games_played": 10, "goals": 10, "assists": 10, "injury_status": "DTD"}
    row = project_player(skater, games, None, set())
    assert (row["scheduled_games"], row["expected_games"], row["note"], row["projected"]) == (4, 2.0, "day_to_day", 10.0)


SKATER_CUR = {"games_played": 10, "goals": 10, "assists": 10}                # 5.0 a game

def test_early_season_leans_on_last_season_then_hands_over():
    prior = {"games_played": 10, "goals": 20, "assists": 20}                 # 10.0 a game
    # 5 games in (weight 0.25): 0.25 * 5.0 + 0.75 * 10.0
    early = {"games_played": 5, "goals": 5, "assists": 5}
    assert blended_points_per_game(early, prior, False, None) == (8.75, "blend", 0.25)
    assert blended_points_per_game({"games_played": 20, "goals": 20, "assists": 20}, prior, False, None)[1:] == ("current", 1.0)
    assert blended_points_per_game({}, prior, False, None) == (10.0, "previous", 0.0)       # nothing played yet
    assert blended_points_per_game(early, None, False, None) == (5.0, "current", 1.0)      # a rookie
    assert blended_points_per_game({}, None, False, None) == (0.0, "none", 0.0)


def test_previous_season_label_follows_the_week():
    assert previous_season_label(datetime(2026, 11, 9, tzinfo=timezone.utc)) == "2025-26"
    assert previous_season_label(datetime(2027, 2, 1, tzinfo=timezone.utc)) == "2025-26"


def test_verdict_has_a_tolerance_band():
    assert verdict(30.0, 20.0) == "exceeded"
    assert verdict(10.0, 20.0) == "below"
    assert verdict(20.8, 20.0) == "met"           # inside 1 point
    assert verdict(41.0, 40.0) == "met"           # inside 5% of 40 (2.0)
    assert verdict(0.0, 0.0) == "met"


def run(fn):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(client[os.environ["DB_NAME"]])
        finally:
            client.close()
    return asyncio.run(go())


def test_closed_week_projection_is_per_game_times_expected_games_and_is_kept():
    async def go(db):
        lid, tid = ObjectId(), ObjectId()
        league = {"_id": lid, "name": "t252", "season_start_date": "2026-11-09", "matchup_length_days": 7}
        gids = [9520001, 9520002, 9520003, 9520004]
        # TOR plays Nov 10, 11 (back-to-back), 13, 15
        for gid, day in zip(gids, ("2026-11-10", "2026-11-11", "2026-11-13", "2026-11-15")):
            await db.games.insert_one({"nhl_game_id": gid, "date": day, "home_team_abbr": "TOR", "away_team_abbr": "BOS"})
        skater_stats = {"games_played": 10, "goals": 10, "assists": 10}           # 3*10 + 2*10 = 50 -> 5.0 a game
        goalie_stats = {"games_played": 10, "wins": 5, "saves": 250, "goals_against": 25}  # 25 + 50 - 25 = 50 -> 5.0
        game = lambda g, a: {"goals": g, "assists": a}
        players = [
            {"name": "Skater", "position": "C", "team": "TOR", **skater_stats,
             "live_stats": {str(gids[0]): game(1, 1), str(gids[2]): game(2, 0)}},       # 5 + 6 = 11
            {"name": "Goalie", "position": "G", "player_type": "goalie", "team": "TOR", **goalie_stats,
             "live_stats": {str(gids[0]): {"wins": 1, "saves": 30, "goals_against": 2}}},
            {"name": "Hurt", "position": "C", "team": "TOR", "injury_status": "IR", **skater_stats, "live_stats": {}},
        ]
        ids = []
        for p in players:
            ids.append(str((await db.players.insert_one(p)).inserted_id))
        for pid in ids:
            await db.player_ownership_periods.insert_one({"team_id": str(tid), "league_id": str(lid), "player_id": pid,
                                                          "acquired_at": datetime(2026, 11, 1, tzinfo=timezone.utc), "released_at": None})
        await db.leagues.insert_one(league)
        await db.matchups.insert_one({"league_id": str(lid), "week": 1, "status": "completed",
                                      "home_team_id": str(tid), "away_team_id": str(ObjectId())})
        try:
            await db.player_season_stats.insert_one({"player_id": ids[2], "season": "2025-26", "season_type": "regular",
                                                     "games_played": 10, "goals": 20, "assists": 20, "sog": 0})
            first = await week_projection(db, league, 1)
            team = first["teams"][str(tid)]["players"]
            skater, goalie, hurt = (team[i] for i in ids)
            assert (skater["expected_games"], skater["projected"], skater["actual"]) == (4, 20.0, 11.0)
            assert skater["result"] == "below"
            assert (goalie["scheduled_games"], goalie["expected_games"], goalie["note"]) == (4, 3, "back_to_back")
            assert goalie["projected"] == 15.0
            assert (hurt["expected_games"], hurt["projected"], hurt["note"], hurt["result"]) == (0, 0.0, "injured", "met")
            assert skater["rate_basis"] == "current"
            assert (hurt["rate_basis"], hurt["current_season_weight"], hurt["points_per_game"]) == ("blend", 0.5, 7.5)

            # A later injury does not rewrite the closed week.
            await db.players.update_one({"_id": ObjectId(ids[0])}, {"$set": {"injury_status": "IR"}})
            again = await week_projection(db, league, 1)
            assert again["teams"][str(tid)]["players"][ids[0]]["expected_games"] == 4
        finally:
            await db.leagues.delete_one({"_id": lid})
            await db.matchups.delete_many({"league_id": str(lid)})
            await db.week_projections.delete_many({"league_id": str(lid)})
            await db.player_ownership_periods.delete_many({"league_id": str(lid)})
            await db.player_season_stats.delete_many({"player_id": ids[2]})
            await db.games.delete_many({"nhl_game_id": {"$in": gids}})
            await db.players.delete_many({"_id": {"$in": [ObjectId(i) for i in ids]}})
    run(go)
