"""Backtest for the planned trade appraisal: age curve, steadiness, and the draft-slot prior with class effects.

    python scripts/backtest_player_appraisal.py check                       # field names the fetch relies on (one season, ~5 rows)
    python scripts/backtest_player_appraisal.py fetch  --out DATA_DIR       # NHL skater seasons, bios and draft picks -> CSV
    python scripts/backtest_player_appraisal.py analyze --data DATA_DIR     # -> DATA_DIR/report.json and report.md
    python scripts/backtest_player_appraisal.py demo   --out DEMO_DIR       # the same analysis on synthetic data with known answers

Run `check` and `fetch` from a machine that can reach api.nhle.com and api-web.nhle.com; no database is touched and the
fetch is resumable (raw responses are kept in DATA_DIR/raw). `analyze` and `demo` are offline.

The fetch needs three things from the NHL, none of which is guessed: every skater season (stats REST `summary`), every
skater's birth date and draft slot (stats REST `bios`), and every draft pick including those who never played (the draft
picks feed). Picks are joined to players on (draft year, overall pick), not on names.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from services import appraisal_backtest as ab  # noqa: E402
from services import appraisal_prospects as ap  # noqa: E402

SUMMARY_FIELDS = {"player_id": ("playerId",), "gp": ("gamesPlayed",), "goals": ("goals",), "assists": ("assists",), "points": ("points",),
                  "shots": ("shots",), "pim": ("penaltyMinutes",), "pp_points": ("ppPoints",), "plus_minus": ("plusMinus",),
                  "toi_pg": ("timeOnIcePerGame",)}
BIOS_FIELDS = {"player_id": ("playerId",), "name": ("skaterFullName", "fullName"), "birth_date": ("birthDate",), "pos": ("positionCode",),
               "draft_year": ("draftYear",), "draft_overall": ("draftOverallPickNo", "draftOverallPick", "overallPickNo")}


def last_complete_season(today: date | None = None) -> int:
    """Start year of the most recent season that has finished (seasons start in October and end the following June)."""
    t = today or date.today()
    return t.year - 1 if t.month >= 7 else t.year - 2


def _pick(row: dict, names: tuple):
    return next((row[n] for n in names if row.get(n) is not None), None)


def _client():
    from nhlpy.nhl_client import NHLClient
    return NHLClient()


def cmd_check(args) -> int:
    from services.season_totals import _fetch_skater_report
    bad = 0
    season = f"{args.season}{args.season + 1}"
    for report, fields in (("summary", SUMMARY_FIELDS), ("bios", BIOS_FIELDS)):
        from nhlpy.api.query.builder import QueryBuilder
        from nhlpy.api.query.filters.game_type import GameTypeQuery
        from nhlpy.api.query.filters.season import SeasonQuery
        ctx = QueryBuilder().build(filters=[SeasonQuery(season_start=season, season_end=season), GameTypeQuery(game_type="2")])
        rows = _client().stats.skater_stats_with_query_context(report_type=report, query_context=ctx, aggregate=True, start=0, limit=5).get("data", [])
        got = set().union(*[r.keys() for r in rows]) if rows else set()
        print(f"\n[{report}] {len(rows)} rows. Fields: {sorted(got)}")
        for ours, names in fields.items():
            ok = any(n in got for n in names)
            bad += 0 if ok else 1
            print(f"  {'ok     ' if ok else 'MISSING'} {ours:<14} <- {' | '.join(names)}")
    import httpx
    r = httpx.get(f"https://api-web.nhle.com/v1/draft/picks/{args.season}/all", timeout=20).json()
    picks = r.get("picks") or []
    print(f"\n[draft picks {args.season}] {len(picks)} picks. Fields: {sorted(picks[0].keys()) if picks else []}")
    for f in ("overallPick", "positionCode"):
        ok = bool(picks) and f in picks[0]
        bad += 0 if ok else 1
        print(f"  {'ok     ' if ok else 'MISSING'} {f}")
    print("\nAll expected fields present." if not bad else f"\n{bad} expected field(s) missing: adjust the *_FIELDS tables at the top of this script.")
    return 1 if bad else 0


def cmd_fetch(args) -> int:
    from services.season_totals import _fetch_skater_report
    import httpx
    out, raw = Path(args.out), Path(args.out) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    last = args.last_season or last_complete_season()
    client = _client()

    def cached(name, produce):
        path = raw / f"{name}.json"
        if path.exists():
            return json.loads(path.read_text())
        data = produce()
        path.write_text(json.dumps(data))
        return data

    seasons, bios = [], {}
    for y in range(args.first_season, last + 1):
        sid = f"{y}{y + 1}"
        for row in cached(f"summary_{y}", lambda: _fetch_skater_report(client, sid, "summary")):
            seasons.append({"season": y, **{k: _pick(row, n) for k, n in SUMMARY_FIELDS.items()}})
        for row in cached(f"bios_{y}", lambda: _fetch_skater_report(client, sid, "bios")):
            rec = {k: _pick(row, n) for k, n in BIOS_FIELDS.items()}
            bios.setdefault(rec["player_id"], rec)
        print(f"season {sid}: {sum(1 for s in seasons if s['season'] == y)} skaters", flush=True)
    picks = []

    async def draft(year):
        async with httpx.AsyncClient() as c:
            resp = await c.get(f"https://api-web.nhle.com/v1/draft/picks/{year}/all", timeout=30)
            resp.raise_for_status()
            return resp.json().get("picks") or []

    for y in range(args.draft_from, (args.draft_to or last) + 1):
        for p in cached(f"picks_{y}", lambda: asyncio.run(draft(y))):
            picks.append({"draft_year": y, "overall": p.get("overallPick"), "position": p.get("positionCode")})
        print(f"draft {y}: {sum(1 for p in picks if p['draft_year'] == y)} picks", flush=True)
    pd.DataFrame(seasons).to_csv(out / "seasons.csv", index=False)
    pd.DataFrame(list(bios.values())).to_csv(out / "players.csv", index=False)
    pd.DataFrame(picks).to_csv(out / "picks.csv", index=False)
    print(f"wrote seasons.csv, players.csv, picks.csv to {out}")
    return 0


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items() if not str(k).startswith("_")}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating,)):
        return None if np.isnan(x) else float(x)
    if isinstance(x, float) and x != x:
        return None
    return x


def data_quality(df, players, picks, last):
    matched = players.dropna(subset=["draft_year", "draft_overall"]).astype({"draft_year": int, "draft_overall": int})
    key = set(zip(matched["draft_year"], matched["draft_overall"]))
    skaters = picks[picks["position"].astype(str).str.upper() != "G"]
    share = skaters.assign(hit=[(int(y), int(o)) in key for y, o in zip(skaters["draft_year"], skaters["overall"])]).groupby("draft_year")["hit"].mean()
    return {"skater_seasons": int(len(df)), "players": int(df["player_id"].nunique()), "share_with_birth_date": round(float(df.groupby("player_id")["birth"].first().notna().mean()), 3),
            "last_season_used": last, "picks_that_reached_the_nhl_by_class": {int(y): round(float(v), 2) for y, v in share.items()}}


def analyze(seasons, players, picks, last, weights=None, n_boot=200, seed=7, cases=None, window=4) -> dict:
    df = ab.prepare(seasons[seasons["season"] <= last], players, weights)
    curves = ab.age_curve(df, n_boot=n_boot, seed=seed)
    report = {"data": data_quality(df, players, picks, last), "weights": weights or ab.DEFAULT_WEIGHTS, "age_curve": curves,
              "steadiness": ab.consistency(df, curves, n_boot=n_boot, seed=seed, window=window),
              "prospects": ap.run(df, picks, last, cases=cases)}
    return _clean(report)


def _fmt_ci(ci): return f"{ci[0]} to {ci[1]}"


def render_markdown(rep: dict, title: str = "Player appraisal backtest") -> str:
    L = [f"# {title}", "", f"Data: {rep['data']['skater_seasons']:,} skater-seasons, {rep['data']['players']:,} players, through the {rep['data']['last_season_used']}-{rep['data']['last_season_used'] + 1} season. "
         f"Production is {' + '.join(f'{v:g} x {k}' for k, v in rep['weights'].items())} per game, as a multiple of the average skater of that season and position.", "",
         "## 1. How players age", ""]
    for g, name in (("F", "Forwards"), ("D", "Defence")):
        c = rep["age_curve"].get(g) or {}
        if "peak_age" not in c:
            L.append(f"- {name}: {c.get('error', 'no data')}")
            continue
        L.append(f"- **{name}**: peak age {c['peak_age']} (90% interval {c['peak_age_ci90'][0]}-{c['peak_age_ci90'][1]}); within 5% of peak from {c['within_5pct_of_peak'][0]} to {c['within_5pct_of_peak'][1]}; "
                 f"first below 95% of peak at {c['first_age_below_95pct']}, below 90% at {c['first_age_below_90pct']}; average yearly change from 34 on: {c['avg_yearly_change_at_34_plus']}.")
    L += ["", "Players who drop out of the league are missing from year-over-year pairs, so the older ages look better than they are; the `retention` column below shows how many qualifiers are still qualifying a year later.", ""]
    for g, name in (("F", "Forwards"), ("D", "Defence")):
        c = rep["age_curve"].get(g) or {}
        if c.get("rows"):
            L += [f"**{name}**", "", "| age | change next year | 90% interval | pairs | index (age 25 = 1) | retention |", "|---|---|---|---|---|---|"]
            L += [f"| {r['age']} | {r['delta']:+.3f} | {_fmt_ci(r['ci90'])} | {r['pairs']} | {r['index']} | {r['retention']} |" for r in c["rows"]]
            L.append("")
    s = rep["steadiness"]
    L += ["## 2. Does steady production delay decline?", ""]
    if "error" in s:
        L.append(s["error"])
    else:
        sl = s["interaction_slope"]
        L += [f"{s['usable_player_seasons']:,} player-seasons with {s['window_seasons']} straight qualifying seasons ({s['steady_players']:,} scored steady, 0.6 or more).",
              f"- Extra production a fully steady player holds per year of age past the peak: **{sl['pct_points_per_year_past_peak']} points of his average** (90% interval {_fmt_ci(sl['ci90'])}).",
              "- Advantage of steady over unsteady by age: " + "; ".join(f"{a}: {v['pct_points']:+} ({_fmt_ci(v['ci90'])})" for a, v in s["advantage_by_age"].items()) + ".",
              f"- The yearly decline steepens by {s['decline_steepening_per_year']} per year of age past the peak, so that slope equals " +
              (f"**{s['delay_years']['years']} years of delay** (90% interval {_fmt_ci(s['delay_years']['ci90'])})." if s.get("delay_years") else "an undefined delay."),
              f"- **Recommended maximum shift: {s['recommended_max_shift_years']} years** (the lower end of the interval, rounded down to a half year). "
              + ("The data cannot rule out no effect at all." if s["recommended_max_shift_years"] == 0 else "")]
        if s.get("bands"):
            L += ["", "| ages | steadiness | n | mean change vs window average | approx se |", "|---|---|---|---|---|"]
            L += [f"| {b['ages']} | {b['steadiness']} | {b['n']} | {b['mean_change_vs_3yr_avg']:+.3f} | {b['approx_se']} |" for b in s["bands"]]
    p = rep["prospects"]
    L += ["", "## 3. Draft slots, draft classes and how fast own results take over", ""]
    if "error" in p:
        L.append(p["error"])
        return "\n".join(L) + "\n"
    ce = p["class_effects"]
    L.append(f"Classes {p['classes'][0]}-{p['classes'][1]}. Players with 82+ NHL games, log of actual vs what their slot predicts, by class:")
    for k, v in ce["groups"].items():
        L.append(f"- {k}: " + (v.get("error") or f"classes differ by an sd of {v['between_class_sd']} (individual players differ by {v['within_class_sd']}); {v['share_of_variance_between_classes']:.0%} of the variance in a class average is real class difference."))
    L.append(f"- Correlation between a class's top-10 and its depth (11-64): **{ce['top_vs_depth_correlation']}** (near 0 means a strong top says nothing about the depth, so they need separate effects).")
    v = p["validation"]
    if "error" in v:
        L.append(v["error"])
    else:
        L += ["", f"Prediction error (weighted MSE of log production next season; lower is better). {v['method']}. Fitted K (games at which own results get half the weight): {v['K_fitted']}.", "",
              "| set | games before | rows | slot only | + class | + own results | own + class |", "|---|---|---|---|---|---|---|"]
        for key, label in (("all_classes", "all classes"), ("latest_3_classes", "latest 3 classes")):
            d = v[key]
            L.append(f"| {label} | all | {d['rows']} | " + " | ".join(str(d["weighted_mse"][m]) for m in ("M0_slot_only", "M1_slot_plus_class", "M2_own_results", "M3_own_plus_class")) + " |")
            for b in d["by_games_before"]:
                L.append(f"| {label} | {b['games_before']} | {b['rows']} | " + " | ".join(str(b[m]) for m in ("M0_slot_only", "M1_slot_plus_class", "M2_own_results", "M3_own_plus_class")) + " |")
        L.append(f"\nClassmates' average result passes through to a player's next season at a slope of {v['all_classes'].get('class_effect_pass_through_slope')} (all classes) and {v['latest_3_classes'].get('class_effect_pass_through_slope')} (latest 3, few rows).")
    if p.get("class_shapes"):
        L += ["", "Shape of each class (value over eight seasons in average-scorer seasons; p95/p99 count the picks above the all-class 95th/99th percentile):", "", "| class | top five (value) | picks | over p95 | over p99 |", "|---|---|---|---|---|"]
        L += [f"| {c['draft_year']} | {', '.join(map(str, c['top5_value']))} | {', '.join(map(str, c['top5_picks']))} | {c['picks_over_p95']} | {c['picks_over_p99']} |" for c in p["class_shapes"]]
    if p.get("cases"):
        L += ["", "## Case studies", ""]
        for c in p["cases"]:
            L.append(f"- {c['name']}: " + (c["error"] if "error" in c else
                     f"pick {c['overall_pick']} in {c['draft_year']} (bucket {c['slot_bucket']}), {c['nhl_games_so_far']} NHL games; slot expectation {c['slot_expectation']}x average, "
                     f"own results {c['own_vs_slot']}x of that, classmates {c['classmates_vs_slot']}x of slot; weight on own results {c['weight_on_own_results']}; expected next season {c['expected_next_season']}x average."))
    return "\n".join(L) + "\n"


def _load(data_dir: Path):
    return (pd.read_csv(data_dir / "seasons.csv"), pd.read_csv(data_dir / "players.csv"), pd.read_csv(data_dir / "picks.csv"))


def _parse_weights(text):
    return {k.strip(): float(v) for k, v in (kv.split("=") for kv in text.split(","))} if text else None


def cmd_analyze(args, data_dir=None, title="Player appraisal backtest") -> int:
    d = Path(data_dir or args.data)
    seasons, players, picks = _load(d)
    last = args.last_season or min(int(seasons["season"].max()), last_complete_season())
    rep = analyze(seasons, players, picks, last, _parse_weights(args.weights), args.boot, args.seed, [c.strip() for c in args.cases.split(",")] if args.cases else None, args.window)
    (d / "report.json").write_text(json.dumps(rep, indent=1))
    (d / "report.md").write_text(render_markdown(rep, title))
    print((d / "report.md").read_text())
    print(f"wrote {d / 'report.json'} and {d / 'report.md'}")
    return 0


def cmd_demo(args) -> int:
    from scripts.appraisal_synth import make
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    s, p, k = make(base=(1.6, 0.9))
    s.to_csv(out / "seasons.csv", index=False)
    p.drop(columns=["trait"]).to_csv(out / "players.csv", index=False)
    k.to_csv(out / "picks.csv", index=False)
    args.last_season = 2025
    return cmd_analyze(args, out, "Player appraisal backtest: SYNTHETIC DATA (planted: forwards peak 27, defence 28, steady players decline up to 2.5 years later)")


def main(argv=None) -> int:
    ap_ = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap_.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--season", type=int, default=last_complete_season())
    f = sub.add_parser("fetch")
    f.add_argument("--out", required=True)
    f.add_argument("--first-season", type=int, default=2005, help="start year of the first season to fetch (default 2005 = 2005-06)")
    f.add_argument("--last-season", type=int, default=None, help="start year of the last complete season (default: computed from today)")
    f.add_argument("--draft-from", type=int, default=2005)
    f.add_argument("--draft-to", type=int, default=None)
    for name in ("analyze", "demo"):
        a = sub.add_parser(name)
        a.add_argument("--data" if name == "analyze" else "--out", required=True)
        a.add_argument("--weights", help="e.g. goals=3,assists=2,shots=0.4 (default goals=1,assists=1: points)")
        a.add_argument("--boot", type=int, default=200)
        a.add_argument("--seed", type=int, default=7)
        a.add_argument("--window", type=int, default=4, help="seasons used to judge steadiness (default 4)")
        a.add_argument("--cases", help='comma-separated player names to show the prior/own/class blend for, e.g. "Matthew Schaefer,Michael Misa"')
        if name == "analyze":
            a.add_argument("--last-season", type=int, default=None)
    args = ap_.parse_args(argv)
    return {"check": cmd_check, "fetch": cmd_fetch, "analyze": cmd_analyze, "demo": cmd_demo}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
