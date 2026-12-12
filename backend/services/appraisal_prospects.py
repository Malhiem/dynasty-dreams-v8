"""Prospect half of the appraisal backtest: what a draft slot is worth, how much that differs by draft class, and how
quickly a player's own results should replace the slot expectation.

Every pick of every class is followed season by season (including picks who never reached the NHL), so the tables are not
inflated by survivors. Expectations come from training classes only; the latest classes are held out for testing, and
every feature for season t+1 uses information through season t only (peers' results included).

Model for the log of next season's production (npg, multiples of an average skater):

    expected  = log prior(slot bucket, age)
    own       = games-weighted average of his past (log npg - log prior)             "beat or missed expectation"
    class     = games-capped average of the same residual over classmates, himself excluded
    Z         = games / (games + K)
    M0 prior only | M1 + shrunk class effect | M2 + Z * own | M3 = prior + (1-Z) * class + Z * own
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from services.appraisal_backtest import MIN_NPG

BUCKETS = [(1, 3), (4, 10), (11, 20), (21, 32), (33, 64), (65, 128), (129, 10_000)]
BUCKET_LABELS = [f"{lo}-{hi}" if hi < 10_000 else f"{lo}+" for lo, hi in BUCKETS]
TOP, DEPTH = (0, 1), (2, 3, 4)            # picks 1-10 and picks 11-64
AGES = np.arange(17, 43)
CAP_GP = 200                              # one veteran classmate should not outweigh several young ones
K_GRID = (20, 40, 60, 100, 150, 250, 400, 800)
GP_BINS = ((0, 0, "no NHL games yet"), (1, 81, "1-81 GP"), (82, 245, "82-245 GP"), (246, 10_000, "246+ GP"))


def bucket_of(overall: int) -> int:
    return next((i for i, (lo, hi) in enumerate(BUCKETS) if lo <= overall <= hi), len(BUCKETS) - 1)


def pick_grid(df: pd.DataFrame, picks: pd.DataFrame, last_season: int) -> pd.DataFrame:
    """One row per skater pick per season from his draft year to last_season + 1 (the +1 row is 'next season', never played)."""
    pk = picks[picks["position"].astype(str).str.upper() != "G"][["draft_year", "overall"]].drop_duplicates().copy()
    pk["draft_year"], pk["overall"] = pk["draft_year"].astype(int), pk["overall"].astype(int)
    pk["bucket"] = pk["overall"].map(bucket_of)
    pk["pick_id"] = np.arange(len(pk))
    ids = df.dropna(subset=["draft_year", "draft_overall"]).drop_duplicates("player_id")
    ids = ids.rename(columns={"draft_overall": "overall"})[["player_id", "draft_year", "overall", "birth"] + (["name"] if "name" in df else [])]
    ids = ids.astype({"draft_year": int, "overall": int}).drop_duplicates(["draft_year", "overall"])
    pk = pk.merge(ids, on=["draft_year", "overall"], how="left")
    seasons = pd.DataFrame({"season": range(int(pk["draft_year"].min()), last_season + 2)})
    g = pk.merge(seasons, how="cross")
    g = g[g["season"] >= g["draft_year"]]
    played = df[["player_id", "season", "gp", "npg", "qual", "season_max_gp"]]
    g = g.merge(played, on=["player_id", "season"], how="left")
    g["gp0"] = g["gp"].fillna(0.0)
    g["qual"] = g["qual"].fillna(False).astype(bool)
    oct1 = pd.to_datetime(g["season"].astype(str) + "-10-01")
    by_birth = np.floor((oct1 - g["birth"]).dt.days / 365.25)
    g["age_i"] = np.where(g["birth"].notna(), by_birth, 18 + g["season"] - g["draft_year"]).clip(AGES[0], AGES[-1]).astype(int)
    return g.sort_values(["pick_id", "season"]).reset_index(drop=True)


def prior_matrix(train: pd.DataFrame, min_cell: int = 15) -> tuple[np.ndarray, pd.DataFrame]:
    """(bucket x age) expected npg among qualifiers, sparse cells interpolated along age within the bucket."""
    q = train[train["qual"]].assign(wn=lambda d: d["npg"] * d["gp"])
    cells = q.groupby(["bucket", "age_i"]).agg(num=("wn", "sum"), den=("gp", "sum"), n=("gp", "size")).reset_index()
    play = train.groupby(["bucket", "age_i"]).agg(p_play=("qual", "mean"), picks=("qual", "size")).reset_index()
    ok = cells[cells["n"] >= min_cell]
    overall = ok.groupby("age_i").apply(lambda d: d["num"].sum() / d["den"].sum(), include_groups=False)
    allage = np.interp(AGES, overall.index.to_numpy(float), overall.to_numpy(float)) if len(overall) else np.ones(len(AGES))
    M = np.tile(allage, (len(BUCKETS), 1))
    for b in range(len(BUCKETS)):
        c = ok[ok["bucket"] == b]
        if len(c):
            M[b] = np.interp(AGES, c["age_i"].to_numpy(float), (c["num"] / c["den"]).to_numpy(float))
    table = cells.merge(play, on=["bucket", "age_i"], how="outer")
    table["rate"] = table["num"] / table["den"]
    table["bucket"] = table["bucket"].map(lambda b: BUCKET_LABELS[int(b)])
    return M, table[["bucket", "age_i", "picks", "p_play", "n", "rate"]].rename(columns={"age_i": "age", "n": "qualifying_seasons"}).round(3)


def _with_residuals(g: pd.DataFrame, M: np.ndarray) -> pd.DataFrame:
    g = g.copy()
    g["lp"] = np.log(M[g["bucket"].to_numpy(), g["age_i"].to_numpy() - AGES[0]])
    played = g["gp0"] > 0
    g["resid"] = np.where(played, np.log(g["npg"].clip(lower=MIN_NPG).fillna(1.0)) - g["lp"], 0.0)
    return g


def _player_residuals(g: pd.DataFrame, min_gp: int = 82) -> pd.DataFrame:
    p = g[g["gp0"] > 0].assign(wr=lambda d: d["gp0"] * d["resid"]).groupby(["draft_year", "pick_id", "bucket"]).agg(gp=("gp0", "sum"), wr=("wr", "sum")).reset_index()
    p = p[p["gp"] >= min_gp]
    p["r"] = p["wr"] / p["gp"]
    return p


def _variance_components(means: pd.Series, n: pd.Series, sigma2: float) -> tuple[float, pd.Series]:
    tau2 = max(0.0, float(means.var(ddof=1)) - float((sigma2 / n).mean())) if len(means) > 2 else 0.0
    return tau2, tau2 / (tau2 + sigma2 / n.clip(lower=1))


def class_effects(g: pd.DataFrame) -> dict:
    """How much classes differ, beyond what slots explain. Residual = log(actual / slot expectation) of players with 82+ NHL
    games (conditional on making it); play_effect = share of pick-seasons that qualified minus what the slot predicts."""
    p = _player_residuals(g)
    sigma2 = float(p.groupby("draft_year")["r"].var(ddof=1).mean()) if len(p) else float("nan")
    groups = {"all": p, "top_1_10": p[p["bucket"].isin(TOP)], "depth_11_64": p[p["bucket"].isin(DEPTH)]}
    out, means = {}, {}
    for name, d in groups.items():
        by = d.groupby("draft_year")["r"].agg(["mean", "size", "var"])
        by = by[by["size"] >= 4]
        if len(by) < 3:
            out[name] = {"error": "fewer than 3 classes with 4+ players"}
            continue
        s2 = float(by["var"].mean())
        tau2, lam = _variance_components(by["mean"], by["size"], s2)
        means[name] = by["mean"]
        out[name] = {"classes": len(by), "between_class_sd": round(tau2 ** 0.5, 4), "within_class_sd": round(s2 ** 0.5, 4),
                     "share_of_variance_between_classes": round(tau2 / (tau2 + s2 / by["size"].mean()), 3)}
    both = pd.concat([means.get("top_1_10"), means.get("depth_11_64")], axis=1, keys=["top", "depth"]).dropna() if len(means) == 3 else pd.DataFrame()
    corr = float(np.corrcoef(both["top"], both["depth"])[0, 1]) if len(both) >= 5 else None
    play = g[g["season"] <= g["draft_year"] + 8].assign(e=lambda d: d["qual"].astype(float))
    exp = play.groupby(["bucket", "age_i"])["e"].transform("mean")
    pe = (play["e"] - exp).groupby(play["draft_year"]).mean()
    table = [{"draft_year": int(y), "mean_log_vs_slot": round(float(m), 3)} for y, m in means.get("all", pd.Series(dtype=float)).items()]
    return {"sigma_within": round(sigma2 ** 0.5, 4) if sigma2 == sigma2 else None, "groups": out, "top_vs_depth_correlation": None if corr is None else round(corr, 3),
            "by_class": table, "play_effect_by_class": {int(y): round(float(v), 3) for y, v in pe.items()}, "_sigma2": sigma2, "_tau2": (out.get("all", {}).get("between_class_sd", 0) or 0) ** 2}


def class_shapes(g: pd.DataFrame, last_season: int) -> list[dict]:
    """Top of each class: value over the first eight seasons in 'average-scorer seasons', and how many picks reach the all-class 95th/99th percentile."""
    g = g.assign(v=lambda d: np.where(d["gp0"] > 0, d["npg"].fillna(0) * d["gp0"] / d["season_max_gp"].fillna(1), 0.0))
    done = g[(g["draft_year"] + 7 <= last_season) & (g["season"] - g["draft_year"] <= 7)]
    val = done.groupby(["draft_year", "pick_id", "overall"])["v"].sum().reset_index()
    if val.empty:
        return []
    p95, p99 = val["v"].quantile([0.95, 0.99])
    rows = []
    for y, d in val.groupby("draft_year"):
        d = d.sort_values("v", ascending=False)
        rows.append({"draft_year": int(y), "top5_value": [round(float(v), 2) for v in d["v"].head(5)], "top5_picks": [int(o) for o in d["overall"].head(5)],
                     "picks_over_p95": int((d["v"] >= p95).sum()), "picks_over_p99": int((d["v"] >= p99).sum())})
    return rows


def _features(g: pd.DataFrame, M: np.ndarray, tau2: float, sigma2: float) -> pd.DataFrame:
    g = _with_residuals(g, M)
    g["wr"] = g["gp0"] * g["resid"]
    by = g.groupby("pick_id")
    g["pgp"] = by["gp0"].cumsum() - g["gp0"]
    g["pwr"] = by["wr"].cumsum() - g["wr"]
    g["own"] = np.where(g["pgp"] > 0, g["pwr"] / g["pgp"].where(g["pgp"] > 0, 1), 0.0)
    g["cw"] = np.minimum(g["pgp"], CAP_GP)
    g["cwr"] = g["cw"] * g["own"]
    g["has"] = (g["pgp"] > 0).astype(float)
    tot = g.groupby(["draft_year", "season"])[["cw", "cwr", "has"]].transform("sum")
    sw, swr, n = tot["cw"] - g["cw"], tot["cwr"] - g["cwr"], tot["has"] - g["has"]
    g["peer"] = np.where(sw > 0, swr / sw.where(sw > 0, 1), 0.0)
    g["peers"] = n
    g["lam"] = tau2 / (tau2 + sigma2 / n.clip(lower=1e-9)) if tau2 > 0 else 0.0
    return g


def _wmse(err, w): return float(np.sum(w * err ** 2) / np.sum(w))


def _predict(ev, K):
    Z = ev["pgp"] / (ev["pgp"] + K)
    m2 = ev["lp"] + Z * ev["own"]
    m3 = ev["lp"] + (1 - Z) * ev["lam"] * ev["peer"] + Z * ev["own"]
    return m2, m3


def _eval_rows(gf: pd.DataFrame) -> pd.DataFrame:
    ev = gf[gf["qual"] & gf["npg"].notna()].copy()
    ev["y"] = np.log(ev["npg"].clip(lower=MIN_NPG))
    return ev


def _fit_K(ev: pd.DataFrame) -> dict:
    fit = {}
    for model, idx in (("M2_own_results", 0), ("M3_own_plus_class", 1)):
        errs = {K: _wmse(ev["y"] - _predict(ev, K)[idx], ev["gp"]) for K in K_GRID}
        fit[model] = min(errs, key=errs.get)
    return fit


def validate(g: pd.DataFrame, last_season: int, min_cell: int = 15, latest: int = 3) -> tuple[dict, pd.DataFrame, dict]:
    """K is fitted once on all classes (one number from a grid of eight). Everything else is leave-one-class-out: for each
    class, the slot tables and the class-effect variances come from the other classes, and its classmates' results
    enter only as of the season before the one being predicted. Strict forward-in-time testing would leave too few classes."""
    g = g[g["season"] <= last_season + 1]
    classes = sorted(y for y in g["draft_year"].unique() if y <= last_season - 1)
    past = g[g["season"] <= last_season]
    M, tables = prior_matrix(past, min_cell)
    ce = class_effects(_with_residuals(past, M))
    gf = _features(g, M, ce["_tau2"], ce["_sigma2"] if ce["_sigma2"] == ce["_sigma2"] else 1.0)
    fit = _fit_K(_eval_rows(gf))
    parts = []
    for c in classes:
        rest = past[past["draft_year"] != c]
        Mc, _ = prior_matrix(rest, min_cell)
        cec = class_effects(_with_residuals(rest, Mc))
        parts.append(_eval_rows(_features(g[g["draft_year"] == c], Mc, cec["_tau2"], cec["_sigma2"] if cec["_sigma2"] == cec["_sigma2"] else 1.0)))
    ev = pd.concat(parts)
    if len(ev) < 100:
        return {"error": f"only {len(ev)} evaluation rows"}, gf, {"M": M, "tables": tables, "ce": ce, "K": fit}

    def models(d):
        return {"M0_slot_only": d["lp"], "M1_slot_plus_class": d["lp"] + d["lam"] * d["peer"],
                "M2_own_results": _predict(d, fit["M2_own_results"])[0], "M3_own_plus_class": _predict(d, fit["M3_own_plus_class"])[1]}

    def summarize(d):
        preds = models(d)
        out = {"rows": len(d), "weighted_mse": {m: round(_wmse(d["y"] - p, d["gp"]), 4) for m, p in preds.items()}, "by_games_before": []}
        for lo, hi, label in GP_BINS:
            sel = d["pgp"].between(lo, hi)
            if sel.sum() >= 15:
                out["by_games_before"].append({"games_before": label, "rows": int(sel.sum()),
                                               **{m: round(_wmse(d.loc[sel, "y"] - p[sel], d.loc[sel, "gp"]), 4) for m, p in preds.items()}})
        has = d[d["peers"] >= 3]
        if len(has) > 30:
            x, yv, w = has["peer"].to_numpy(), (has["y"] - has["lp"]).to_numpy(), has["gp"].to_numpy(float)
            xm, ym = np.average(x, weights=w), np.average(yv, weights=w)
            out["class_effect_pass_through_slope"] = round(float(np.sum(w * (x - xm) * (yv - ym)) / np.sum(w * (x - xm) ** 2)), 3)
        return out

    recent = ev[ev["draft_year"] > classes[-1] - latest]
    result = {"method": "leave-one-class-out; K fitted on all classes", "K_fitted": fit, "all_classes": summarize(ev),
              f"latest_{latest}_classes": summarize(recent)}
    return result, gf, {"M": M, "tables": tables, "ce": ce, "K": fit}


def case_studies(gf: pd.DataFrame, params: dict, names: list[str], last_season: int) -> list[dict]:
    out = []
    for nm in names:
        rows = gf[(gf["season"] == last_season + 1) & (gf.get("name", pd.Series(dtype=str)).astype(str).str.lower() == nm.strip().lower())] if "name" in gf else gf.iloc[0:0]
        if rows.empty:
            out.append({"name": nm, "error": "not in the cached data (never played, or not in the draft classes fetched)"})
            continue
        r = rows.iloc[0]
        K = params["K"]["M3_own_plus_class"]
        Z = r["pgp"] / (r["pgp"] + K)
        post = r["lp"] + (1 - Z) * r["lam"] * r["peer"] + Z * r["own"]
        out.append({"name": nm, "draft_year": int(r["draft_year"]), "overall_pick": int(r["overall"]), "slot_bucket": BUCKET_LABELS[int(r["bucket"])],
                    "age_next_season": int(r["age_i"]), "nhl_games_so_far": int(r["pgp"]), "slot_expectation": round(float(np.exp(r["lp"])), 3),
                    "own_vs_slot": round(float(np.exp(r["own"])), 3), "weight_on_own_results": round(float(Z), 3), "classmates_vs_slot": round(float(np.exp(r["peer"])), 3),
                    "classmates_with_games": int(r["peers"]), "class_shrink": round(float(r["lam"]), 3), "expected_next_season": round(float(np.exp(post)), 3)})
    return out


def run(df: pd.DataFrame, picks: pd.DataFrame, last_season: int, min_cell: int = 15, cases: list[str] | None = None) -> dict:
    g = pick_grid(df, picks, last_season)
    classes = sorted(y for y in g["draft_year"].unique() if y <= last_season - 1)
    if len(classes) < 6:
        return {"error": f"need at least 6 draft classes with results; have {len(classes)}"}
    validation, gf, params = validate(g, last_season, min_cell)
    return {"classes": [int(classes[0]), int(classes[-1])], "slot_tables": params["tables"].to_dict("records"),
            "class_effects": {k: v for k, v in class_effects(_with_residuals(g[g["season"] <= last_season], params["M"])).items() if not k.startswith("_")},
            "class_shapes": class_shapes(g, last_season), "validation": validation,
            "cases": case_studies(gf, params, cases, last_season) if cases else []}
