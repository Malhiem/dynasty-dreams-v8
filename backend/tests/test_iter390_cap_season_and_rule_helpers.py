"""Pure rules: a player's cap hit, which season a contract obligation belongs to, and the minimum-games warning."""
from datetime import datetime, timezone

import pytest

from services.salary_policy import applicable_season, obligation_year, season_end, season_ended, season_year
from utils.cap_treatment import apply_minors_treatment, effective_cap_hit, resolve_full_aav
from utils.roster_rules import check_min_games_played

NOW = datetime(2026, 11, 20, tzinfo=timezone.utc)


@pytest.mark.parametrize("player,expected", [
    ({"contract": {"aav": 4_000_000}, "cap_hit": 1, "salary": 2}, 4_000_000),
    ({"contract": {"aav": 0}, "cap_hit": 3_500_000, "salary": 2}, 3_500_000),
    ({"cap_hit": "not a number", "salary": 2_000_000}, 2_000_000),
    ({"cap_hit": None, "salary": None}, 950_000),
    ({"contract": {"aav": -5}}, 950_000),
    ({}, 950_000),
])
def test_a_full_cap_hit_comes_from_the_contract_then_the_cap_hit_then_the_salary_then_the_rookie_default(player, expected):
    assert resolve_full_aav(player) == expected


def test_a_custom_rookie_default_is_used_when_nothing_is_on_file():
    assert resolve_full_aav({}, default_rookie_aav=775_000) == 775_000


@pytest.mark.parametrize("treatment,player,expected", [
    ("full", {"age": 30}, 3_000_000), ("none", {"age": 30}, 0.0), ("default", {"age": 30}, 900_000.0),
    ("tiered", {"age": 20}, 1_500_000.0), ("tiered", {"is_prospect": True, "age": 30}, 1_500_000.0),
    ("tiered", {"age": 24}, 3_000_000.0), ("tiered", {"age": "unknown"}, 3_000_000.0),
    ("TIERED", {"age": 21}, 1_500_000.0), ("something-else", {"age": 30}, 3_000_000.0), (None, {"age": 30}, 3_000_000.0),
])
def test_minor_league_players_count_against_the_cap_by_the_leagues_treatment(treatment, player, expected):
    assert apply_minors_treatment(player, base_aav=3_000_000, is_in_minors=True, treatment=treatment, default_rookie_aav=900_000) == expected


def test_players_outside_the_minors_always_count_in_full():
    for treatment in ("none", "default", "tiered"):
        assert apply_minors_treatment({"age": 19}, base_aav=2_000_000, is_in_minors=False, treatment=treatment) == 2_000_000


def test_effective_cap_hit_applies_the_treatment_only_to_players_the_lineup_places_in_the_minors():
    prospect = {"_id": "p1", "age": 20, "contract": {"aav": 2_000_000}}
    league = {"minors_cap_treatment": "tiered", "default_rookie_aav": 800_000}
    assert effective_cap_hit(prospect, lineup={"p1": {"section": "minors"}}, league=league) == 1_000_000
    assert effective_cap_hit(prospect, lineup={"p1": {"section": "bench"}}, league=league) == 2_000_000
    assert effective_cap_hit(prospect, lineup=None, league=league) == 2_000_000
    assert effective_cap_hit({"age": 20}, lineup={"x": {"section": "minors"}}, league={"minors_cap_treatment": "none"}) == 950_000, "no id, so nobody can place the player in the minors"
    assert effective_cap_hit({"_id": "p2"}, lineup={"p2": {"section": "MINORS"}}, league={"minors_cap_treatment": "default", "default_rookie_aav": 600_000}) == 600_000


def test_the_season_is_over_when_marked_complete_or_when_its_end_date_has_passed():
    assert season_year({"current_season_year": 2026}) == 2026 and season_year({}) == datetime.now(timezone.utc).year
    assert season_end({}) is None and season_end({"season_end_date": "not a date"}) is None
    assert season_end({"season_end_date": "2026-04-10"}) == datetime(2026, 4, 11, tzinfo=timezone.utc), "a bare date includes its whole last day"
    assert season_end({"season_end_date": "2026-04-10T12:00:00Z"}) == datetime(2026, 4, 10, 12, tzinfo=timezone.utc)
    assert season_ended({"current_season_status": "complete"}, NOW) is True
    assert season_ended({"current_season_year": 2026, "season_end_date": "2026-04-10"}, NOW) is True
    assert season_ended({"current_season_year": 2026, "season_end_date": "2026-12-31"}, NOW) is False
    assert season_ended({"current_season_year": 2027, "season_end_date": "2026-04-10"}, NOW) is False, "a renewed league keeps old dates until its schedule is set"
    assert applicable_season({"current_season_year": 2026, "season_end_date": "2026-04-10"}, NOW) == 2027
    assert applicable_season({"current_season_year": 2026}, NOW) == 2026


def test_a_contract_obligation_belongs_to_its_stated_year_else_the_year_it_was_created_else_the_current_season():
    league = {"current_season_year": 2026}
    assert obligation_year({"season_year": 2028, "year": 2030}, league) == 2028 and obligation_year({"year": "2029"}, league) == 2029
    assert obligation_year({"created_at": "2025-07-01T00:00:00Z"}, league) == 2025
    assert obligation_year({"created_at": datetime(2024, 3, 1)}, league) == 2024, "stored datetimes work like ISO strings"
    assert obligation_year({"created_at": "garbage"}, league) == 2026 and obligation_year({}, league) == 2026


def test_the_minimum_games_rule_warns_only_for_players_below_the_threshold():
    assert check_min_games_played({}, {"games_played": 3}) is None and check_min_games_played({"min_games_played": 0}, {}) is None
    warning = check_min_games_played({"min_games_played": 50}, {"name": "Rookie Rick", "games_played": 12})
    assert warning.startswith("Rookie Rick has 12 games played; league min is 50.")
    assert check_min_games_played({"min_games_played": 50}, {"games_played": 50}) is None
    assert check_min_games_played({"min_games_played": 5}, {}).startswith("player has 0 games played")
