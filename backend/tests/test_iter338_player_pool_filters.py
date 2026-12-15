"""The player pool: every filter, availability view and time window the Players page offers."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401

NOW = datetime.now(timezone.utc)


class Pool:
    def __init__(self, db, team, users):
        self.db, self.team, self.league_id, self.owner = db, team, team["league_id"], team["owner"]
        self.mark = uuid.uuid4().hex[:8]
        self.nhl = f"Z{self.mark[:4].upper()}"
        self.stranger = users()
        db.teams.delete_many({"league_id": self.league_id, "_id": {"$ne": ObjectId(team["id"])}})
        self.ids = {}
        for key, position, points, extra in [
            ("center", "C", 50, {}), ("left", "LW", 40, {"injury_status": "IR"}), ("right", "RW", 30, {"injury_status": "Healthy", "minors_eligible": True}),
            ("lhd", "LHD", 20, {}), ("defense", "D", 10, {"minors_eligible": False}), ("goalie", "G", 5, {"wins": 3, "saves": 100}),
        ]:
            self.ids[key] = str(db.players.insert_one({"name": f"Zq {self.mark} {key}", "position": position, "team": self.nhl, "points": points,
                                                       "goals": points // 2, "assists": points - points // 2, "plus_minus": 1, "games_played": 10, **extra}).inserted_id)

    def rows(self, **params):
        params.setdefault("search", self.mark)
        params.setdefault("limit", 50)
        response = requests.get(f"{API_URL}/api/players", params=params, headers=self.owner["headers"], timeout=20)
        assert response.status_code == 200, response.text
        return response.json()

    def names(self, **params):
        return [p["name"].rsplit(" ", 1)[-1] for p in self.rows(**params)["players"]]

    def league(self, **params):
        return self.names(league_id=self.league_id, **params)

    def own(self, *keys):
        self.db.teams.update_one({"_id": ObjectId(self.team["id"])}, {"$set": {"roster": [self.ids[k] for k in keys]}})


@pytest.fixture
def pool(private_team, security_db, security_users):
    world = Pool(security_db, private_team, security_users)
    try:
        yield world
    finally:
        for coll in ("players",):
            security_db[coll].delete_many({"team": world.nhl})
        pids = list(world.ids.values())
        for coll in ("player_game_logs", "player_season_stats", "player_news", "waiver_claims", "trade_block_items", "ownership_snapshots", "watchlists"):
            security_db[coll].delete_many({"player_id": {"$in": pids}}) if coll != "watchlists" else security_db[coll].delete_many({"league_id": world.league_id})
        security_db.drafts.delete_many({"league_id": world.league_id})


def test_players_can_be_found_by_name_team_position_and_sorted(pool):
    assert sorted(pool.names()) == sorted(["center", "left", "right", "lhd", "defense", "goalie"])
    assert len(pool.names(search=pool.nhl)) == 6, "the search also matches the NHL team"
    assert len(pool.names(nhl_team=pool.nhl)) == 6 and pool.names(nhl_team="NOPE") == []
    assert sorted(pool.names(position="w")) == ["left", "right"]
    assert sorted(pool.names(position="D")) == ["defense", "lhd"]
    assert sorted(pool.names(position="skt")) == sorted(["center", "left", "right", "lhd", "defense"])
    assert pool.names(position="g") == ["goalie"]
    assert pool.names(sort_by="points") == ["center", "left", "right", "lhd", "defense", "goalie"]
    assert pool.names(sort_by="points", sort_dir="asc") == ["goalie", "defense", "lhd", "right", "left", "center"]
    assert pool.names(sort_by="name", sort_dir="asc") == sorted(pool.ids)
    body = pool.rows(limit=4, page=2)
    assert (body["total"], body["pages"], body["page"], len(body["players"])) == (6, 2, 2, 2)


def test_injured_and_minor_league_eligible_filters(pool):
    assert pool.names(injured="true") == ["left"]
    assert sorted(pool.names(injured="false")) == sorted(["center", "right", "lhd", "defense", "goalie"])
    assert pool.names(minors_eligible="true") == ["right"]
    assert sorted(pool.names(minors_eligible="false")) == sorted(["center", "left", "lhd", "defense", "goalie"])


def test_availability_views_inside_a_league(pool):
    pool.own("center", "left")
    everyone = pool.rows(league_id=pool.league_id)["players"]
    held = {p["name"].rsplit(" ", 1)[-1]: p for p in everyone}
    assert held["center"]["owned_by_team_id"] == pool.team["id"] and held["goalie"]["owned_by_team_id"] is None
    assert held["center"]["league_pct"] > 0 and held["goalie"]["league_pct"] == 0
    assert sorted(pool.league(availability="owned")) == ["center", "left"]
    assert sorted(pool.league(availability="free_agent")) == sorted(["right", "lhd", "defense", "goalie"])
    pool.own()
    assert pool.league(availability="owned") == []
    assert pool.league(availability="watchlist") == []
    assert pool.league(availability="watchlist_or_own") == []
    assert pool.league(availability="trade_block") == []
    assert pool.league(availability="waivers") == []

    toggle = requests.post(f"{API_URL}/api/watchlist/toggle", headers=pool.owner["headers"], json={"player_id": pool.ids["goalie"], "league_id": pool.league_id}, timeout=10)
    assert toggle.json()["added"] is True
    assert pool.league(availability="watchlist") == ["goalie"]
    pool.own("lhd")
    assert sorted(pool.league(availability="watchlist_or_own")) == ["goalie", "lhd"]
    flagged = {p["name"].rsplit(" ", 1)[-1]: p for p in pool.rows(league_id=pool.league_id, availability="watchlist")["players"]}
    assert flagged["goalie"]["is_in_watchlist"] is True

    pool.db.trade_block_items.insert_one({"league_id": pool.league_id, "player_id": pool.ids["right"], "team_id": pool.team["id"]})
    assert pool.league(availability="trade_block") == ["right"]
    pool.db.waiver_claims.insert_one({"league_id": pool.league_id, "player_id": pool.ids["defense"], "status": "pending", "team_id": pool.team["id"],
                                      "processes_at": (NOW + timedelta(hours=5)).isoformat()})
    assert pool.league(availability="waivers") == ["defense"]
    row = pool.rows(league_id=pool.league_id, availability="waivers")["players"][0]
    assert row["is_on_waivers"] is True and row["waiver_status"]["on_waivers"] is True and row["waiver_status"]["processes_at"]


def test_team_filters_and_the_pending_waiver_players_who_sort_first(pool):
    pool.own("center", "goalie")
    assert sorted(pool.league(fantasy_team_id=pool.team["id"])) == ["center", "goalie"]
    assert "center" not in pool.league(exclude_team_id=pool.team["id"])
    assert "center" in pool.league(exclude_team_id=pool.team["id"], include_my_team="true")
    for key, hours in (("defense", 9), ("lhd", 2)):
        pool.db.waiver_claims.insert_one({"league_id": pool.league_id, "player_id": pool.ids[key], "status": "pending", "processes_at": (NOW + timedelta(hours=hours)).isoformat()})
    pool.db.waiver_claims.insert_one({"league_id": pool.league_id, "player_id": pool.ids["lhd"], "status": "pending", "processes_at": (NOW + timedelta(hours=1)).isoformat()})
    pool.db.waiver_claims.insert_one({"league_id": pool.league_id, "player_id": pool.ids["right"], "status": "pending"})
    first = pool.league(waivers_first="true", sort_by="points")
    assert first[:3] == ["lhd", "defense", "right"], "soonest-clearing waiver first, then the rest by points"
    assert first[3:] == ["center", "left", "goalie"]
    assert pool.league(waivers_first="false", sort_by="points")[0] == "center"


def test_players_already_drafted_in_the_league_can_be_hidden(pool):
    pool.db.drafts.insert_one({"league_id": pool.league_id, "status": "completed", "picks": [{"player_id": pool.ids["center"]}, {"player_id": None}]})
    rows = pool.rows(league_id=pool.league_id, undrafted_only="true")["players"]
    assert "center" not in [p["name"].rsplit(" ", 1)[-1] for p in rows]
    everyone = {p["name"].rsplit(" ", 1)[-1]: p for p in pool.rows(league_id=pool.league_id)["players"]}
    assert "center" in everyone and everyone["center"]["status_flags"] != everyone["goalie"]["status_flags"]


def test_each_row_carries_news_trend_start_and_fantasy_points(pool):
    for key, age in (("center", 2), ("left", 15), ("right", 30), ("lhd", 90)):
        pool.db.player_news.insert_one({"player_id": pool.ids[key], "headline": f"{key} news", "summary": "s", "url": "u", "source": "x", "published_at": NOW - timedelta(days=age)})
    pool.db.player_news.insert_one({"player_id": pool.ids["defense"], "headline": "bad date", "published_at": "not-a-date"})
    pool.db.ownership_snapshots.insert_one({"player_id": pool.ids["center"], "global_pct": 1.0, "snapshot_at": NOW - timedelta(days=9), "snapshot_date": (NOW - timedelta(days=9)).strftime("%Y-%m-%d")})
    pool.own("center")
    rows = {p["name"].rsplit(" ", 1)[-1]: p for p in pool.rows(league_id=pool.league_id)["players"]}
    assert [rows[k]["news_signal"] for k in ("center", "left", "right", "lhd", "defense")] == ["fresh", "stale", "cold", None, None]
    assert rows["center"]["news_headline"] == "center news" and rows["defense"]["news_age_days"] is None
    assert rows["center"]["pct_change_7d"] is not None and rows["goalie"]["pct_change_7d"] is None
    assert rows["center"]["start_pct"] > 0 and rows["left"]["start_pct"] == 0, "an injured-reserve player starts for nobody"
    assert rows["center"]["age"] is None or rows["center"]["age"] > 0
    assert rows["center"]["pct_change_window"] and "ownership_change" in pool.rows(league_id=pool.league_id)


def test_ownership_columns_sort_the_whole_page(pool):
    pool.own("lhd", "defense")
    names = pool.league(sort_by="league_pct")
    assert set(names[:2]) == {"lhd", "defense"}
    ordered = pool.rows(league_id=pool.league_id, sort_by="fpts")["players"]
    values = [p.get("fantasy_points") or 0 for p in ordered]
    assert values == sorted(values, reverse=True)
    assert all(p["pct_change"] is None or isinstance(p["pct_change"], (int, float)) for p in pool.rows(sort_by="pct_change")["players"])


def test_a_recent_window_totals_the_game_logs_and_other_seasons_come_from_the_cache(pool):
    pool.db.player_game_logs.insert_many([
        {"player_id": pool.ids["center"], "date_dt": NOW - timedelta(days=2), "goals": 2, "assists": 1, "points": 3, "plus_minus": 1, "sog": 5, "ppg": 1, "shg": 0, "hits": 2, "blocks": 1},
        {"player_id": pool.ids["center"], "date_dt": NOW - timedelta(days=3), "goals": 1, "assists": 0, "points": 1, "plus_minus": 0, "sog": 2, "ppg": 0, "shg": 0, "hits": 0, "blocks": 0},
        {"player_id": pool.ids["center"], "date_dt": NOW - timedelta(days=40), "goals": 9, "assists": 9, "points": 18, "plus_minus": 0, "sog": 0, "ppg": 0, "shg": 0, "hits": 0, "blocks": 0},
    ])
    week = {p["name"].rsplit(" ", 1)[-1]: p for p in pool.rows(timeframe="7d")["players"]}
    assert pool.rows(timeframe="7d")["timeframe_supported"] is True
    assert (week["center"]["goals"], week["center"]["points"], week["center"]["games_played_window"]) == (3, 4, 2)
    assert week["center"]["category_breakdown"]["SOG"] == 7
    assert week["goalie"]["games_played_window"] == 0 and week["goalie"]["category_breakdown"]["G"] == 0
    assert pool.rows(timeframe="60d")["players"][0]["games_played_window"] == 3

    pool.db.player_season_stats.insert_one({"player_id": pool.ids["center"], "season": "2024-25", "season_type": "regular", "goals": 30, "assists": 20, "points": 50,
                                            "plus_minus": 5, "games_played": 80, "sog": 200, "ppg": 10, "shg": 1, "hits": 40, "blocks": 20})
    pool.db.player_season_stats.insert_one({"player_id": pool.ids["center"], "season": "2023-24", "season_type": "playoffs", "goals": 4, "points": 6, "games_played": 8})
    last = pool.rows(timeframe="2024-25")
    byname = {p["name"].rsplit(" ", 1)[-1]: p for p in last["players"]}
    assert last["timeframe_supported"] is True and byname["center"]["points"] == 50 and byname["center"]["category_breakdown"]["HIT"] == 40
    assert byname["goalie"]["games_played"] == 0
    assert pool.rows(timeframe="2024-playoffs")["timeframe_supported"] is False, "no cached 2024-25 playoff rows"
    assert {p["name"].rsplit(" ", 1)[-1]: p for p in pool.rows(timeframe="2023-playoffs")["players"]}["center"]["goals"] == 4
    assert pool.rows(timeframe="2023-24")["timeframe_supported"] is False, "no cached regular-season rows for 2023-24"
    assert pool.rows(timeframe="decade")["timeframe_supported"] is False


def test_the_matchup_window_follows_the_leagues_current_matchup_period(pool):
    pool.db.player_game_logs.insert_one({"player_id": pool.ids["center"], "date_dt": NOW - timedelta(days=1), "goals": 1, "assists": 1, "points": 2, "plus_minus": 0,
                                         "sog": 1, "ppg": 0, "shg": 0, "hits": 0, "blocks": 0})
    start, end = NOW - timedelta(days=3), NOW + timedelta(days=3)
    for period in ({"start_date": start.isoformat(), "end_date": end.isoformat()}, {"start_date": "oops", "end_date": "oops"}, {}):
        pool.db.leagues.update_one({"_id": ObjectId(pool.league_id)}, {"$set": {"schedule_metadata": {"current_matchup_period": period}}})
        body = pool.rows(timeframe="matchup", league_id=pool.league_id)
        assert body["timeframe"] == "matchup"
    assert pool.rows(timeframe="today")["timeframe"] == "today"
