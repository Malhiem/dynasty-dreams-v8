"""Behaviour of the shared minors-eligibility rules in utils/roster_rules.py.

These replace source-text checks that looked for particular lines in routes/roster.py
and routes/players.py. The rule now lives in one place, so it is tested by calling it.
"""
from datetime import datetime, timezone

import pytest
from freezegun import freeze_time
from hypothesis import given, strategies as st

from utils.roster_rules import (
    DEFAULT_PROSPECT_MAX_AGE,
    DEFAULT_PROSPECT_MAX_GAMES,
    career_games,
    compute_minor_eligible,
    minors_limits,
    player_age,
)


@freeze_time("2026-02-10")
def test_age_subtracts_a_year_before_the_birthday():
    # Born 13 Jan 1997: already 29 on 10 Feb 2026. Born 13 Mar 1997: still 28.
    assert player_age({"birth_date": "1997-01-13"}) == 29
    assert player_age({"birth_date": "1997-03-13"}) == 28


@freeze_time("2026-02-10")
def test_age_on_the_birthday_itself_counts_the_new_year():
    assert player_age({"birth_date": "2000-02-10"}) == 26
    assert player_age({"birth_date": "2000-02-11"}) == 25


@freeze_time("2026-02-10")
def test_age_accepts_timestamps_dates_and_alternate_field_names():
    assert player_age({"birth_date": "2004-07-01T00:00:00Z"}) == 21
    assert player_age({"birth_date": datetime(2004, 7, 1, tzinfo=timezone.utc)}) == 21
    assert player_age({"date_of_birth": "2004-07-01"}) == 21
    assert player_age({"dob": "2004-07-01"}) == 21


def test_birth_date_wins_over_a_stale_stored_age():
    with freeze_time("2026-02-10"):
        assert player_age({"birth_date": "2004-07-01", "age": 40}) == 21


def test_age_falls_back_to_the_stored_field_when_the_birth_date_is_missing_or_unreadable():
    assert player_age({"age": 23}) == 23
    assert player_age({"age": "23"}) == 23
    assert player_age({"birth_date": "", "age": 19}) == 19
    assert player_age({"birth_date": "not a date", "age": 19}) == 19


def test_age_is_unknown_when_nothing_usable_is_recorded():
    assert player_age({}) is None
    assert player_age({"age": None}) is None
    assert player_age({"age": "n/a"}) is None


def test_career_games_prefers_the_career_total_then_the_season_total_then_unknown():
    assert career_games({"career_games_played": 30, "games_played": 5}) == 30
    assert career_games({"career_games_played": None, "games_played": 5}) == 5
    assert career_games({"career_games_played": "x", "games_played": "7"}) == 7
    assert career_games({"career_games_played": 0}) == 0
    assert career_games({}) is None
    assert career_games({"games_played": "bad"}) is None


def test_limits_default_to_24_and_100():
    assert (DEFAULT_PROSPECT_MAX_AGE, DEFAULT_PROSPECT_MAX_GAMES) == (24, 100)
    assert minors_limits(None) == (24, 100)
    assert minors_limits({}) == (24, 100)


def test_league_administration_values_beat_the_older_minors_fields():
    assert minors_limits({"prospect_max_age": 21, "prospect_max_career_games": 40}) == (21, 40)
    assert minors_limits({"minors_max_age": 22, "minors_max_career_games": 25}) == (22, 25)
    both = {"prospect_max_age": 21, "minors_max_age": 22, "prospect_max_career_games": 40, "minors_max_career_games": 25}
    assert minors_limits(both) == (21, 40)


def test_blank_or_unreadable_limits_fall_through_to_the_next_source():
    assert minors_limits({"prospect_max_age": "", "minors_max_age": 22}) == (22, 100)
    assert minors_limits({"prospect_max_age": "old", "prospect_max_career_games": None}) == (24, 100)


@freeze_time("2026-02-10")
class TestEligibility:
    league = {"prospect_max_age": 22, "prospect_max_career_games": 25}

    def test_within_both_limits_is_eligible(self):
        assert compute_minor_eligible({"birth_date": "2005-01-01", "career_games_played": 10}, self.league)

    def test_over_the_age_limit_loses_the_status_even_with_few_games(self):
        assert not compute_minor_eligible({"birth_date": "2000-01-01", "career_games_played": 0}, self.league)

    def test_over_the_games_limit_loses_the_status_even_when_young(self):
        assert not compute_minor_eligible({"birth_date": "2005-01-01", "career_games_played": 26}, self.league)

    def test_a_prospect_flag_does_not_override_either_limit(self):
        old = {"birth_date": "1990-01-01", "player_type": "prospect", "minor_eligible": True}
        assert not compute_minor_eligible(old, self.league)

    def test_unknown_values_count_as_within_the_limit(self):
        assert compute_minor_eligible({}, self.league)
        assert compute_minor_eligible({"birth_date": "2005-01-01"}, self.league)
        assert compute_minor_eligible({"career_games_played": 3}, self.league)

    def test_the_limits_themselves_are_inclusive(self):
        # Turned 22 a month ago, exactly 25 games.
        assert compute_minor_eligible({"birth_date": "2004-01-10", "career_games_played": 25}, self.league)

    def test_no_league_uses_the_defaults(self):
        assert compute_minor_eligible({"age": 24, "career_games_played": 100})
        assert not compute_minor_eligible({"age": 25, "career_games_played": 100})
        assert not compute_minor_eligible({"age": 24, "career_games_played": 101})


@given(age=st.integers(16, 45), games=st.integers(0, 1500),
       max_age=st.integers(18, 30), max_games=st.integers(0, 400))
def test_eligibility_is_exactly_within_both_limits(age, games, max_age, max_games):
    league = {"prospect_max_age": max_age, "prospect_max_career_games": max_games}
    player = {"age": age, "career_games_played": games}
    assert compute_minor_eligible(player, league) == (age <= max_age and games <= max_games)
