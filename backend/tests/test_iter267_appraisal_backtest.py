"""The appraisal backtest on synthetic data with planted answers: it must find real effects and must not invent ones.

Offline: nothing here touches the NHL or the database."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from scripts import backtest_player_appraisal as cli
from scripts.appraisal_synth import make
from services import appraisal_backtest as ab
from services import appraisal_prospects as ap

BASE = (1.6, 0.9)


@pytest.fixture(scope="module")
def world():
    s, p, k = make(seed=11, base=BASE)
    df = ab.prepare(s, p)
    return {"s": s, "p": p, "k": k, "df": df, "curves": ab.age_curve(df, n_boot=60)}


def test_production_is_normalised_per_season_and_position(world):
    q = world["df"][world["df"]["qual"]]
    mean = q.groupby(["season", "pos_group"]).apply(lambda d: (d["npg"] * d["gp"]).sum() / d["gp"].sum(), include_groups=False)
    assert np.allclose(mean.to_numpy(), 1.0)


def test_age_curve_finds_the_planted_peaks_and_the_decline(world):
    f, d = world["curves"]["F"], world["curves"]["D"]
    assert 26 <= f["peak_age"] <= 29 and 27 <= d["peak_age"] <= 30
    assert d["peak_age"] >= f["peak_age"] - 1                      # defence peak later, as planted
    assert f["first_age_below_90pct"] is not None and f["avg_yearly_change_at_34_plus"] < -0.08
    young = [r for r in f["rows"] if r["age"] == 21][0]
    assert young["delta"] > 0.08                                   # development ramp
    assert all(0 < r["retention"] <= 1 for r in f["rows"] if not np.isnan(r["retention"]))


def test_next_season_value_counts_a_player_who_stops_as_zero(world):
    rows = ab.steadiness_rows(world["df"], world["curves"])
    gone = rows[rows["value_n"] == 0]
    assert len(gone) > 50 and np.allclose(gone["y"], -1.0)


def test_steady_players_decline_later_when_that_is_planted(world):
    r = ab.consistency(world["df"], world["curves"], n_boot=150)
    lo, hi = r["interaction_slope"]["ci90"]
    assert lo > 0 and r["interaction_slope"]["pct_points_per_year_past_peak"] > 0.5
    assert r["delay_years"]["years"] > 0 and r["recommended_max_shift_years"] <= 4.0


@pytest.mark.parametrize("seed", [11, 12])
def test_no_effect_is_reported_when_none_is_planted(seed):
    s, p, _ = make(seed=seed, steady_shift=0.0, base=BASE)
    df = ab.prepare(s, p)
    curves = ab.age_curve(df, n_boot=40)
    r = ab.consistency(df, curves, n_boot=150)
    lo, hi = r["interaction_slope"]["ci90"]
    assert lo <= 0 <= hi
    assert r["recommended_max_shift_years"] == 0.0


def test_a_classmate_average_excludes_the_player_himself():
    rows = []
    for pid, gp, npg in ((1, 50, 1.0), (2, 100, np.exp(0.2)), (3, 100, np.exp(-0.4))):
        for season, g in ((2020, gp), (2021, 0)):
            rows.append({"pick_id": pid, "draft_year": 2019, "season": season, "bucket": 0, "age_i": 20, "gp0": g, "gp": g, "npg": npg if g else np.nan,
                         "qual": bool(g), "season_max_gp": 82.0})
    f = ap._features(pd.DataFrame(rows), np.ones((len(ap.BUCKETS), len(ap.AGES))), tau2=0.0, sigma2=1.0)
    nxt = f[f["season"] == 2021].set_index("pick_id")
    assert nxt.loc[1, "peer"] == pytest.approx((0.2 * 100 - 0.4 * 100) / 200)       # only players 2 and 3
    assert nxt.loc[2, "peer"] == pytest.approx((0.0 * 50 - 0.4 * 100) / 150)
    assert nxt.loc[1, "own"] == pytest.approx(0.0) and nxt.loc[3, "own"] == pytest.approx(-0.4)
    first = f[f["season"] == 2020]
    assert (first["peer"] == 0).all() and (first["pgp"] == 0).all()                  # nothing is known before the first season


def test_prospect_model_uses_picks_who_never_played_and_beats_the_slot_alone(world):
    out = ap.run(world["df"], world["k"], 2025)
    play = {(r["bucket"], r["age"]): r["p_play"] for r in out["slot_tables"] if r["p_play"] == r["p_play"]}
    assert play[("1-3", 22)] > 0.5 > play[("129+", 22)]                              # late picks mostly never reach the NHL
    v = out["validation"]["all_classes"]
    mse = v["weighted_mse"]
    assert mse["M2_own_results"] < mse["M0_slot_only"] * 0.9
    fresh = [b for b in v["by_games_before"] if b["games_before"] == "no NHL games yet"][0]
    assert fresh["M1_slot_plus_class"] < fresh["M0_slot_only"]                       # classmates help before he has played
    assert fresh["M2_own_results"] == fresh["M0_slot_only"]                          # own results cannot, with none
    assert v["class_effect_pass_through_slope"] > 0
    assert out["validation"]["K_fitted"]["M2_own_results"] in ap.K_GRID


def test_class_effects_and_case_studies(world):
    name = world["df"].loc[(world["df"]["draft_year"] == 2016) & (world["df"]["draft_overall"] == 1), "name"].iloc[0]
    out = ap.run(world["df"], world["k"], 2025, cases=[name, "Nobody Here"])
    assert out["class_effects"]["groups"]["depth_11_64"]["between_class_sd"] > 0.03
    case, missing = out["cases"]
    assert case["overall_pick"] == 1 and case["draft_year"] == 2016 and 0 < case["weight_on_own_results"] < 1
    assert "error" in missing
    assert len(out["class_shapes"]) >= 10


def test_last_complete_season():
    assert cli.last_complete_season(date(2026, 12, 12)) == 2025
    assert cli.last_complete_season(date(2026, 8, 1)) == 2025
    assert cli.last_complete_season(date(2026, 3, 1)) == 2024


def test_demo_writes_a_report(tmp_path, capsys):
    assert cli.main(["demo", "--out", str(tmp_path), "--boot", "30", "--cases", "Nobody Here"]) == 0
    md = (tmp_path / "report.md").read_text()
    assert "SYNTHETIC DATA" in md and "Recommended maximum shift" in md and "## 3. Draft slots" in md and "nan" not in md.lower()
    assert (tmp_path / "report.json").exists()
