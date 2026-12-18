"""Check the NHL stats field names the season-totals refresh relies on.

Run it from any machine that can reach api.nhle.com (no database needed):

    python scripts/check_nhl_fields.py [season_id]

It fetches one row of each report and prints the fields it found, marking any
that services/season_totals.py reads but the NHL no longer returns. Exit code 1
when something is missing.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.season_totals import EXPECTED_REPORT_FIELDS, season_for  # noqa: E402

SUMMARY = ("playerId", "gamesPlayed", "goals", "assists", "points", "plusMinus", "penaltyMinutes", "ppGoals",
           "ppPoints", "shGoals", "shPoints", "gameWinningGoals", "otGoals", "shots", "shootingPct", "evGoals",
           "evPoints", "pointsPerGame", "timeOnIcePerGame", "faceoffWinPct")
GOALIE = ("playerId", "gamesPlayed", "gamesStarted", "wins", "losses", "otLosses", "saves", "savePct",
          "goalsAgainstAverage", "goalsAgainst", "shotsAgainst", "shutouts", "timeOnIce")


def main(season_id):
    from nhlpy.nhl_client import NHLClient
    from nhlpy.api.query.builder import QueryBuilder
    from nhlpy.api.query.filters.game_type import GameTypeQuery
    from nhlpy.api.query.filters.season import SeasonQuery
    client = NHLClient()
    ctx = QueryBuilder().build(filters=[SeasonQuery(season_start=season_id, season_end=season_id), GameTypeQuery(game_type="2")])
    bad = 0
    for report, wanted in (("summary", SUMMARY), ("realtime", EXPECTED_REPORT_FIELDS["realtime"]),
                           ("faceoffwins", EXPECTED_REPORT_FIELDS["faceoffwins"])):
        rows = client.stats.skater_stats_with_query_context(
            report_type=report, query_context=ctx, aggregate=True, start=0, limit=5).get("data", [])
        got = set().union(*[r.keys() for r in rows]) if rows else set()
        print(f"\n[{report}] {len(rows)} sample rows. Fields: {sorted(got)}")
        for f in wanted:
            ok = f in got
            bad += 0 if ok else 1
            print(f"  {'ok     ' if ok else 'MISSING'} {f}")
    goalies = client.stats.goalie_stats_summary(start_season=season_id, end_season=season_id, aggregate=True, start=0, limit=5)
    got = set().union(*[r.keys() for r in goalies]) if goalies else set()
    print(f"\n[goalie summary] {len(goalies)} sample rows. Fields: {sorted(got)}")
    for f in GOALIE:
        ok = f in got
        bad += 0 if ok else 1
        print(f"  {'ok     ' if ok else 'MISSING'} {f}")
    print("\nAll expected fields present." if not bad else f"\n{bad} expected field(s) missing.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else season_for()["id"]))
