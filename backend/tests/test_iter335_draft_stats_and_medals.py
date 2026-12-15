"""Draft inspection: pick-speed stats, floor trades and the draft class's medals."""
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

START = datetime(2026, 10, 1, 18, 0, tzinfo=timezone.utc)


class Draft:
    def __init__(self, fixture, db, users):
        self.db, self.league_id, self.owner = db, fixture["league_id"], fixture["owner"]
        self.stranger = users()
        self.players = []
        self.id = None

    def make(self, **fields):
        doc = {"league_id": self.league_id, "status": "completed", "total_rounds": 2, "team_abbrs": ["AAA", "BBB"], "picks": [], **fields}
        self.id = str(self.db.drafts.insert_one(doc).inserted_id)
        return self.id

    def player(self, name, position, **stats):
        pid = self.db.players.insert_one({"name": f"{name}", "position": position, **stats}).inserted_id
        self.players.append(pid)
        return str(pid)

    def get(self, path, who=None, draft_id=None):
        return requests.get(f"{API_URL}/api/drafts/{draft_id or self.id}/{path}", headers=(who or self.owner)["headers"], timeout=20)


@pytest.fixture
def draft(private_team, security_db, security_users):
    world = Draft(private_team, security_db, security_users)
    try:
        yield world
    finally:
        security_db.drafts.delete_many({"league_id": world.league_id})
        security_db.trades.delete_many({"league_id": world.league_id})
        security_db.players.delete_many({"_id": {"$in": world.players}})


def _pick(overall, team, seconds, player_id=None, name="Pick", position="C"):
    return {"overall": overall, "team": team, "timestamp": (START + timedelta(seconds=seconds)).isoformat(), "player_id": player_id,
            "player": {"name": name, "position": position}}


def test_only_league_members_see_draft_stats_and_bad_ids_are_rejected(draft):
    draft.make()
    assert draft.get("stats", who={"headers": {}}).status_code == 401
    assert draft.get("stats", who=draft.stranger).status_code == 403
    assert draft.get("stats", draft_id=str(ObjectId())).status_code == 404
    assert draft.get("stats", draft_id="not-an-id").status_code in (400, 404)


def test_pick_speed_is_averaged_overall_and_per_team_from_the_drafts_start(draft):
    draft.make(started_at=START.isoformat(), current_pick=5, picks=[
        _pick(1, "AAA", 10), _pick(2, "BBB", 70), _pick(3, "AAA", 90),             # AAA: 10 and 20 s, BBB: 60 s
        _pick(4, "BBB", 90 + 25 * 3600),                                           # a day-long pause is ignored
        {"overall": 5, "team": "AAA", "timestamp": "garbage"},                     # an unreadable timestamp is skipped
    ])
    body = draft.get("stats").json()
    assert (body["current_pick"], body["total_picks"], body["picks_made"]) == (5, 4, 5)
    assert body["avg_seconds_per_pick"] == 30.0
    assert body["fastest"] == {"team": "AAA", "avg_seconds": 15.0, "picks": 2}
    assert body["slowest"] == {"team": "BBB", "avg_seconds": 60.0, "picks": 1}
    assert body["floor_trades"] == 0 and body["latest_floor_trade"] is None


def test_a_draft_with_no_picks_has_no_timings_and_the_scheduled_time_anchors_the_first_pick(draft):
    draft.make()
    empty = draft.get("stats").json()
    assert empty["avg_seconds_per_pick"] is None and empty["fastest"] is None and empty["current_pick"] == 1
    draft.db.drafts.update_one({"_id": ObjectId(draft.id)}, {"$set": {"scheduled_time": START.isoformat(), "picks": [_pick(1, "AAA", 45)]}})
    assert draft.get("stats").json()["avg_seconds_per_pick"] == 45.0


def test_trades_that_moved_picks_during_the_draft_are_counted_and_the_latest_is_summarised(draft):
    did = draft.make(team_map={"AAA": {"id": "team-a"}, "BBB": {"id": "team-b"}})
    recent = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
    older = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    base = {"league_id": draft.league_id, "status": "completed", "draft_id": did}
    draft.db.trades.insert_one({**base, "updated_at": older, "team_a_id": "team-a", "team_b_id": "team-b", "assets": []})
    draft.db.trades.insert_one({**base, "updated_at": recent, "proposer_team_id": "team-a", "target_team_id": "team-b", "assets": [
        {"type": "draft_pick", "from_team_id": "team-a", "pick_number": 3}, {"type": "draft_pick", "from_team_id": "team-b", "overall": 9},
        {"type": "draft_pick", "from_team_id": "team-b"}, {"type": "player"}]})
    draft.db.trades.insert_one({**base, "status": "rejected"})
    body = draft.get("stats").json()
    latest = body["latest_floor_trade"]
    assert body["floor_trades"] == 2
    assert (latest["team_a_abbr"], latest["team_b_abbr"]) == ("AAA", "BBB")
    assert latest["team_a_picks"] == ["#3"] and latest["team_b_picks"] == ["#9", "#?"]
    assert 100 <= latest["seconds_ago"] <= 600


def test_the_draft_class_hands_out_medals_to_the_best_three_in_each_position_group(draft):
    draft.db.leagues.update_one({"_id": ObjectId(draft.league_id)}, {"$set": {"scoring_format": "head_to_head"}})
    stars = [draft.player(f"Center {i}", "C", goals=g, assists=a, points=g + a, games_played=gp)
             for i, (g, a, gp) in enumerate([(30, 20, 60), (25, 20, 60), (20, 20, 60), (10, 5, 60), (0, 0, 60)])]
    wing = draft.player("Winger", "LW", goals=10, assists=0, points=10, games_played=10)
    defence = draft.player("Defender", "D", goals=2, assists=8, points=10, games_played=20)
    goalie = draft.player("Goalie", "G", wins=20, saves=900, games_played=40)
    picks = [_pick(i + 1, "AAA", i, pid, f"Center {i}", "C") for i, pid in enumerate(stars)]
    picks += [_pick(10, "BBB", 10, wing, "Winger", "LW"), _pick(11, "BBB", 11, defence, "Defender", "D"), _pick(12, "BBB", 12, goalie, "Goalie", "G"),
              _pick(13, "BBB", 13, None, "Skipped", "C"), _pick(14, "BBB", 14, str(ObjectId()), "Unknown player", "RW")]
    draft.make(picks=picks)
    body = draft.get("player-stats").json()
    assert body["is_h2h"] is True and body["scoring_format"] == "head_to_head"
    by_name = {r["name"]: r for r in body["picks"]}
    assert [by_name[f"Center {i}"]["medal"] for i in range(5)] == ["gold", "silver", "bronze", None, None]
    assert by_name["Winger"]["medal"] == "gold" and by_name["Winger"]["position_group"] == "W"
    assert by_name["Defender"]["position_group"] == "D" and by_name["Defender"]["medal"] == "gold"
    assert by_name["Goalie"]["is_goalie"] is True and by_name["Goalie"]["career_stats"]["wins"] == 20
    assert by_name["Unknown player"]["fantasy_points"] == 0.0 and by_name["Unknown player"]["medal"] is None, "no stats, no medal"
    assert "Skipped" not in by_name, "a pick without a player id is not listed"
    assert [r["overall"] for r in body["picks"]] == sorted(r["overall"] for r in body["picks"])
    assert by_name["Center 0"]["fantasy_points_per_game"] == round(by_name["Center 0"]["fantasy_points"] / 60, 2)


def test_player_stats_for_a_bad_or_missing_draft(draft):
    assert draft.get("player-stats", draft_id=str(ObjectId())).status_code == 404
    draft.make()
    assert draft.get("player-stats").json()["picks"] == []
