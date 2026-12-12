"""Synthetic NHL-shaped data with known answers, for testing the appraisal backtest and for `backtest_player_appraisal.py demo`.

Planted truths: forwards peak at 27 and defence at 28; a `steady` trait lowers season-to-season noise and (when
steady_shift > 0) delays decline by up to that many years; slot sets talent; each class has its own top-end and depth shift.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _age_effect(a, peak, shift):
    x = a if a <= peak else max(peak, a - shift)
    return -0.5 * ((x - peak) / 6.0) ** 2


def make(seed=11, first_class=2005, last_class=2021, last_season=2025, steady_shift=2.5, class_sd=0.15, base=(0.45, 0.25)):
    rng = np.random.default_rng(seed)
    picks, players, rows = [], [], []
    top_shift = {y: rng.normal(0, class_sd) for y in range(first_class, last_class + 1)}
    depth_shift = {y: rng.normal(0, class_sd) for y in range(first_class, last_class + 1)}
    pid = 0

    def career(birth_year, draft_year, overall, theta, pos, trait):
        nonlocal pid
        pid += 1
        peak = 28.0 if pos == "D" else 27.0
        birth = pd.Timestamp(f"{birth_year}-{rng.integers(1, 13):02d}-15")
        rate = base[1] if pos == "D" else base[0]
        in_league = False
        for season in range(max(birth_year + 18, draft_year or 0, first_class), last_season + 1):
            a = season - birth_year
            if a > 39:
                break
            true = theta + _age_effect(a, peak, steady_shift * trait) + rng.normal(0, 0.25 * (1 - 0.85 * trait))
            if np.exp(true) < 0.55 or rng.random() < 0.06:
                if in_league and rng.random() < 0.25:
                    in_league = False
                continue
            in_league = True
            gp = int(rng.integers(20, 83)) if rng.random() < 0.2 else int(rng.integers(68, 83))
            pts = rng.poisson(max(np.exp(true) * rate * gp, 0.1))
            g = rng.binomial(pts, 0.4)
            rows.append({"player_id": pid, "season": season, "gp": gp, "goals": g, "assists": pts - g})
        players.append({"player_id": pid, "name": f"Player {pid}", "birth_date": birth.strftime("%Y-%m-%d"), "pos": pos,
                        "draft_year": draft_year, "draft_overall": overall, "trait": trait})

    for y in range(first_class, last_class + 1):
        for overall in range(1, 225):
            pos = rng.choice(["C", "L", "R", "D", "G"], p=[0.22, 0.2, 0.2, 0.3, 0.08])
            picks.append({"draft_year": y, "overall": overall, "position": pos})
            if pos == "G":
                continue
            theta = 0.55 - 0.3 * np.log(overall) + rng.normal(0, 0.3)
            theta += top_shift[y] if overall <= 10 else depth_shift[y] if overall <= 64 else 0.0
            career(y - 18 - int(rng.random() < 0.3), y, overall, theta, str(pos), float(rng.beta(2, 2)))
    for _ in range(1500):                                    # veterans drafted before the picks table starts, and undrafted
        by = int(rng.integers(1970, 1992))
        career(by, None, None, rng.normal(-0.05, 0.3), str(rng.choice(["C", "L", "R", "D"], p=[0.25, 0.22, 0.22, 0.31])), float(rng.beta(2, 2)))
    return pd.DataFrame(rows), pd.DataFrame(players), pd.DataFrame(picks)
