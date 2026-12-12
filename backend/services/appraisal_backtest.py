"""Backtest behind the planned trade appraisal: how players age, whether steady production delays decline, and how far
a prospect's own results should move us off the expectation for his draft slot.

Pure functions over three tables (see `scripts/backtest_player_appraisal.py` for how they are fetched and cached):

  seasons  player_id, season (start year), gp, goals, assists [, shots, pim, pp_points, ...]   NHL regular season
  players  player_id, name, birth_date, pos, draft_year, draft_overall (null when undrafted)
  picks    draft_year, overall, position                                                       every pick, played or not

Production is `score / gp`, where score is a weighted sum of stat columns (default goals + assists), divided by the league
mean for that season and position group (F or D), so every number reads "multiples of an average skater" and scoring
eras cancel. A season qualifies when the player played at least QUAL_SHARE of the most games anyone played that season,
which also handles shortened seasons. Goalies are left out: their results are too noisy to fit here.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

QUAL_SHARE = 0.5
DEFAULT_WEIGHTS = {"goals": 1.0, "assists": 1.0}
MIN_NPG = 0.05


def prepare(seasons: pd.DataFrame, players: pd.DataFrame, weights: dict | None = None, qual_share: float = QUAL_SHARE) -> pd.DataFrame:
    """One row per skater-season with npg (normalised production per game), qual, age (at Oct 1) and age_i."""
    p = players.drop_duplicates("player_id").copy()
    p = p[p["pos"].astype(str).str.upper() != "G"]
    p["pos_group"] = np.where(p["pos"].astype(str).str.upper() == "D", "D", "F")
    p["birth"] = pd.to_datetime(p["birth_date"], errors="coerce")
    cols = [c for c in ("player_id", "name", "birth", "pos_group", "draft_year", "draft_overall") if c in p.columns]
    df = seasons.merge(p[cols], on="player_id", how="inner")
    df = df[df["gp"] > 0].copy()
    df["score"] = sum(df[c].fillna(0) * float(k) for c, k in (weights or DEFAULT_WEIGHTS).items())
    df["season_max_gp"] = df.groupby("season")["gp"].transform("max")
    df["qual"] = df["gp"] >= qual_share * df["season_max_gp"]
    q = df[df["qual"]].groupby(["season", "pos_group"]).agg(s=("score", "sum"), g=("gp", "sum"))
    df = df.join((q["s"] / q["g"]).rename("league_ppg"), on=["season", "pos_group"])
    df["npg"] = (df["score"] / df["gp"]) / df["league_ppg"]
    oct1 = pd.to_datetime(df["season"].astype(int).astype(str) + "-10-01")
    df["age"] = (oct1 - df["birth"]).dt.days / 365.25
    df["age_i"] = np.floor(df["age"])
    return df.reset_index(drop=True)


def _rng(seed): return np.random.default_rng(seed)


def _cluster_counts(rng, n: int, n_boot: int) -> np.ndarray:
    """(n_boot, n) bootstrap multiplicities: resampling whole players keeps each player's seasons together."""
    return rng.multinomial(n, np.full(n, 1.0 / n), size=n_boot)


def _support(counts: pd.Series, min_n: int, ref: int) -> list[int]:
    ok = set(int(a) for a, n in counts.items() if n >= min_n)
    if not ok:
        return []
    ref = ref if ref in ok else min(ok, key=lambda a: abs(a - ref))
    lo = hi = ref
    while lo - 1 in ok:
        lo -= 1
    while hi + 1 in ok:
        hi += 1
    return list(range(lo, hi + 1))


def _log_index(delta: np.ndarray, ref_j: int) -> np.ndarray:
    """log of the age index (1.0 at the reference age) from per-age year-over-year log changes."""
    cum = np.concatenate([[0.0], np.cumsum(delta)])
    return cum - cum[ref_j]


def _pairs(df: pd.DataFrame) -> pd.DataFrame:
    q = df[df["qual"] & df["age"].notna() & (df["npg"] > 0)]
    nxt = q[["player_id", "season", "npg", "gp"]].assign(season=lambda d: d["season"] - 1)
    m = q[["player_id", "season", "npg", "gp", "age_i", "pos_group"]].merge(nxt, on=["player_id", "season"], suffixes=("", "_n"))
    m["y"] = np.log(m["npg_n"] / m["npg"])
    m["w"] = 2 * m["gp"] * m["gp_n"] / (m["gp"] + m["gp_n"])
    return m


def age_curve(df: pd.DataFrame, ref_age: int = 25, min_pairs: int = 40, n_boot: int = 200, seed: int = 7) -> dict:
    """Delta method: the average year-over-year change in production at each age, from players who qualified in both
    seasons, weighted by games, with a player-level bootstrap. `index` is the cumulative curve (1.0 at ref_age).

    Players who fall out of the league drop out of the pairs, so the older ages read better than they are; `retention`
    (share of qualifiers at that age who qualify again next season) shows how much that matters."""
    rng, pairs = _rng(seed), _pairs(df)
    qual = df[df["qual"] & df["age"].notna()]
    nxt = qual[["player_id", "season"]].assign(season=lambda d: d["season"] - 1).assign(back=1)
    out = {}
    for g in ("F", "D"):
        m = pairs[pairs["pos_group"] == g]
        sup = _support(m["age_i"].astype(int).value_counts(), min_pairs, ref_age)
        if not sup:
            out[g] = {"error": f"fewer than {min_pairs} year-over-year pairs at any age"}
            continue
        m = m[m["age_i"].between(sup[0], sup[-1])]
        ai = m["age_i"].astype(int).to_numpy() - sup[0]
        wy, w, A = (m["w"] * m["y"]).to_numpy(), m["w"].to_numpy(), len(sup)
        codes, uni = pd.factorize(m["player_id"])

        def deltas(rw):
            num, den = np.bincount(ai, weights=rw * wy, minlength=A), np.bincount(ai, weights=rw * w, minlength=A)
            return np.divide(num, den, out=np.zeros(A), where=den > 0)

        d0 = deltas(np.ones(len(ai)))
        boots = np.array([deltas(c[codes]) for c in _cluster_counts(rng, len(uni), n_boot)])
        ref_j = int(np.clip(ref_age - sup[0], 0, A))
        L0 = _log_index(d0, ref_j)
        peaks = np.array([sup[0] + int(np.argmax(_log_index(b, ref_j))) for b in boots])
        lo, hi = np.percentile(boots, [5, 95], axis=0)
        q = qual[qual["pos_group"] == g].merge(nxt, on=["player_id", "season"], how="left")
        ret = q.groupby("age_i")["back"].apply(lambda s: s.notna().mean())
        n_by = np.bincount(ai, minlength=A)
        rows = [{"age": sup[j], "delta": round(float(d0[j]), 4), "ci90": [round(float(lo[j]), 4), round(float(hi[j]), 4)],
                 "pairs": int(n_by[j]), "index": round(float(np.exp(L0[j])), 4),
                 "retention": round(float(ret.get(sup[j], np.nan)), 3)} for j in range(A)]
        ages = [sup[0] + j for j in range(A + 1)]
        peak = ages[int(np.argmax(L0))]
        top = float(L0.max())
        near = [a for a, v in zip(ages, L0) if v >= top + np.log(0.95)]
        after = [(a, v) for a, v in zip(ages, L0) if a > peak]
        below = lambda frac: next((a for a, v in after if v < top + np.log(frac)), None)
        late = [d0[j] for j in range(A) if sup[j] >= 34]
        out[g] = {"_ages": np.array(ages, float), "_log_index": L0, "peak_age": peak, "peak_age_ci90": [int(np.percentile(peaks, 5)), int(np.percentile(peaks, 95))],
                  "within_5pct_of_peak": [min(near), max(near)], "first_age_below_95pct": below(0.95),
                  "first_age_below_90pct": below(0.90), "avg_yearly_change_at_34_plus": round(float(np.mean(late)), 4) if late else None,
                  "rows": rows}
    return out


def steadiness_rows(df: pd.DataFrame, curves: dict | None = None, window: int = 4, cv_zero: float | None = None, trend_gate: float = 0.9,
                    avail_gate: float = 0.8, min_age: int = 26) -> pd.DataFrame:
    """One row per (player, season t) with `window` straight qualifying seasons ending at t, with the value of season t+1.

    steady = 1 - spread/cv_zero (default: the 90th percentile of spread scores 0), where spread is the sd of log
    production over the window after removing the population age curve (so ordinary aging is not mistaken for volatility;
    without `curves` it is the plain CV). It is 0 when the latest season is below trend_gate of the average of the others
    (steadily declining is not steady), and halved when any season in the window was below avail_gate of the games played that year.
    Next season's value counts whoever stops playing as 0: a player who falls out of the league produces nothing for a
    fantasy team, and dropping him would flatter the old and the declining. Value = npg x share of the season's games."""
    q = df[df["qual"] & df["age"].notna() & (df["npg"] > 0)]
    r = q[["player_id", "season", "npg", "gp", "season_max_gp", "age", "pos_group"]].copy()
    r["share0"] = r["gp"] / r["season_max_gp"]
    for k in range(1, window):
        prev = q[["player_id", "season", "npg", "gp", "season_max_gp"]].assign(season=lambda d, k=k: d["season"] + k)
        prev[f"npg{k}"], prev[f"share{k}"] = prev["npg"], prev["gp"] / prev["season_max_gp"]
        r = r.merge(prev[["player_id", "season", f"npg{k}", f"share{k}"]])
    nxt = df[["player_id", "season", "npg", "gp", "season_max_gp"]].assign(season=lambda d: d["season"] - 1)
    nxt["value_n"] = nxt["npg"] * np.minimum(nxt["gp"] / nxt["season_max_gp"], 1.0)
    r = r.merge(nxt[["player_id", "season", "value_n"]], how="left")
    r["value_n"] = r["value_n"].fillna(0.0)
    r = r[(r["season"] < df["season"].max()) & (r["age"] >= min_age)].copy()
    cols = ["npg"] + [f"npg{k}" for k in range(1, window)]
    arr = r[cols].to_numpy()
    m = arr.mean(axis=1)
    if curves:
        grp, age = r["pos_group"].to_numpy(), r["age"].to_numpy()
        expect = np.zeros_like(arr)
        for g, c in curves.items():
            if "_log_index" in c:
                for j in range(window):
                    expect[grp == g, j] = np.interp(age[grp == g] - j, c["_ages"], c["_log_index"])
        spread = (np.log(arr) - expect).std(axis=1, ddof=1)
    else:
        spread = arr.std(axis=1, ddof=1) / m
    zero = cv_zero if cv_zero else float(np.quantile(spread, 0.9))
    s = np.clip(1 - spread / zero, 0, 1)
    s = np.where(r["npg"] < trend_gate * arr[:, 1:].mean(axis=1), 0.0, s)
    share = np.minimum.reduce([r[f"share{k}"] for k in range(window)])
    r["steady"] = np.where(share < avail_gate, s * 0.5, s)
    r["level"], r["late"] = np.log(m), np.log(r["npg"] / m)
    r["y"] = r["value_n"] / m - 1                  # next season's value against the window average, in plain ratio terms
    r.attrs["spread_zero"] = zero
    return r.reset_index(drop=True)


def _wls(X, y, w):
    sw = np.sqrt(w)
    return np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)[0]


def consistency(df: pd.DataFrame, curves: dict, n_boot: int = 200, seed: int = 7, window: int = 4, **gates) -> dict:
    """Does steadiness slow decline, and by how many years?

    Regression of next-season production relative to the window average (a ratio, since fantasy points are linear in
    production) on age, age², position, talent level, the latest season's deviation (regression to the mean) and
    steadiness, plus steadiness x years past the position's peak. The steadiness main effect soaks up any flat advantage
    (a steadier player is simply easier to measure); the interaction is the evidence for a later decline: how many
    extra percentage points of his average a fully steady player holds per year of age beyond the peak.

    A delay of d years makes the advantage grow by d x (how fast the yearly decline steepens with age, from the age curve)
    per year past the peak, so slope / steepening is the delay in years. The recommended maximum is the lower end of the 90% player-level bootstrap interval, rounded down to a half
    year and capped at 4, so it is 0 whenever the data cannot rule out "no delay"."""
    r = steadiness_rows(df, curves, window=window, **gates)
    if len(r) < 200:
        return {"error": f"only {len(r)} usable player-seasons"}
    rng = _rng(seed)
    codes, uni = pd.factorize(r["player_id"])
    peak = r["pos_group"].map({g: c.get("peak_age", 27) for g, c in curves.items()}).fillna(27).to_numpy(float)
    age = r["age"].to_numpy()
    past_peak = np.maximum(0.0, age - peak)
    X = np.c_[np.ones(len(r)), age - 30.0, (age - 30.0) ** 2, (r["pos_group"] == "D").astype(float), r["level"], r["late"], r["steady"], r["steady"] * past_peak]
    y, w = r["y"].to_numpy(), np.ones(len(r))
    b0 = _wls(X, y, w)
    counts = _cluster_counts(rng, len(uni), n_boot)
    boots = np.array([_wls(X, y, w * c[codes]) for c in counts])
    f_peak = curves.get("F", {}).get("peak_age", 27)
    ages_eval = (f_peak + 1, f_peak + 3, f_peak + 5, f_peak + 7)
    advantage = {str(a): {"pct_points": round(float(b0[6] + b0[7] * (a - f_peak)) * 100, 1),
                          "ci90": [round(float(np.percentile(boots[:, 6] + boots[:, 7] * (a - f_peak), q)) * 100, 1) for q in (5, 95)]}
                 for a in ages_eval}
    curv = []                    # how fast the yearly decline itself steepens with age past the peak: points per year per year
    for c in curves.values():
        pts = [(x["age"], x["delta"]) for x in c.get("rows", []) if c["peak_age"] <= x["age"] <= 36]
        if len(pts) >= 4:
            curv.append(-np.polyfit(*zip(*pts), 1)[0])
    yearly = float(np.mean(curv)) if curv else float("nan")
    slope = {"pct_points_per_year_past_peak": round(float(b0[7]) * 100, 2), "ci90": [round(float(np.percentile(boots[:, 7], q)) * 100, 2) for q in (5, 95)]}
    delay = None
    rec = 0.0
    if yearly > 0.002:
        lo, hi = np.percentile(boots[:, 7], [5, 95]) / yearly
        delay = {"years": round(float(b0[7] / yearly), 2), "ci90": [round(float(lo), 2), round(float(hi), 2)]}
        rec = float(min(4.0, np.floor(max(0.0, lo) * 2) / 2))
    bands = []
    for name, a_lo, a_hi in (("26-29", 26, 30), ("30-32", 30, 33), ("33+", 33, 99)):
        for label, lo_s, hi_s in (("unsteady", 0, 0), ("mixed", 1e-9, 0.6 - 1e-9), ("steady", 0.6, 1.01)):
            sel = (r["age"] >= a_lo) & (r["age"] < a_hi) & (r["steady"] >= lo_s) & (r["steady"] <= hi_s)
            if sel.sum() >= 15:
                ws, ys = np.ones(int(sel.sum())), r.loc[sel, "y"].to_numpy()
                bands.append({"ages": name, "steadiness": label, "n": int(sel.sum()), "mean_change_vs_3yr_avg": round(float(np.average(ys, weights=ws)), 4),
                              "approx_se": round(float(np.sqrt(np.cov(ys, aweights=ws)) / np.sqrt(sel.sum())), 4)})
    return {"window_seasons": window, "usable_player_seasons": len(r), "spread_scored_zero_at": round(float(r.attrs.get("spread_zero", float("nan"))), 3), "steady_players": int((r["steady"] >= 0.6).sum()), "advantage_by_age": advantage, "interaction_slope": slope,
            "decline_steepening_per_year": round(yearly, 4), "delay_years": delay, "recommended_max_shift_years": rec, "bands": bands}
