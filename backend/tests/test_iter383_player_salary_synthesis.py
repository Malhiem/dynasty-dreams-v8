"""A player with no stored contract gets a salary from his production: tiers for skaters by points, tiers for goalies by fantasy points, within league-wide bounds."""
import pytest

from routes import roster


@pytest.fixture()
def fantasy(monkeypatch):
    value = {"fpts": 0.0}
    monkeypatch.setitem(roster._deps, "calculate_fantasy_points", lambda player, config: value["fpts"])
    return value


def test_a_stored_contract_or_salary_always_wins_in_order_of_preference():
    salary = roster._synthesize_player_salary
    assert salary({"contract": {"aav": 4_000_000, "salary": 9}, "salary": 8, "cap_hit": 7}) == 4_000_000.0
    assert salary({"contract": {"salary": 3_000_000}, "salary": 8, "cap_hit": 7}) == 3_000_000.0
    assert salary({"contract": {}, "salary": 2_500_000, "cap_hit": 7}) == 2_500_000.0
    assert salary({"cap_hit": 1_100_000}) == 1_100_000.0
    assert salary({"salary": 0}) == 0.0, "an explicit zero is a real salary"


@pytest.mark.parametrize("points,expected", [
    (0, 950_000), (9, 950_000 + 9 * 40_000), (10, 1_500_000), (29, 1_500_000 + 19 * 75_000), (30, 3_000_000), (59, 3_000_000 + 29 * 90_000),
    (60, 6_000_000), (99, 6_000_000 + 39 * 100_000), (100, 11_000_000), (130, 11_000_000 + 30 * 70_000), (200, 13_500_000),
])
def test_skater_salaries_step_up_with_points_and_stop_at_the_league_ceiling(fantasy, points, expected):
    assert roster._synthesize_player_salary({"position": "C", "points": points}) == float(expected)


@pytest.mark.parametrize("fpts,expected", [(0, 1_200_000), (99.9, 1_200_000), (100, 3_500_000), (179, 3_500_000), (180, 6_000_000), (299, 6_000_000), (300, 9_500_000)])
def test_goalie_salaries_follow_fantasy_points_whether_flagged_by_type_or_position(fantasy, fpts, expected):
    fantasy["fpts"] = fpts
    assert roster._synthesize_player_salary({"position": "G"}) == float(expected)
    assert roster._synthesize_player_salary({"player_type": "goalie", "position": "C", "points": 500}) == float(expected), "type wins over the listed position"


def test_missing_points_count_as_zero_and_an_unscored_goalie_gets_the_lowest_tier(fantasy):
    assert roster._synthesize_player_salary({"position": "D", "points": None}) == 950_000.0
    fantasy["fpts"] = None
    assert roster._synthesize_player_salary({"position": "G"}) == 1_200_000.0
