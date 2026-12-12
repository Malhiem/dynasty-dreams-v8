"""Season-by-season NHL regular-season rows for the player card, from the NHL player profile (`seasonTotals`).

Real figures only: a statistic the NHL profile doesn't carry for a season is simply not a column (hits and blocks, for
instance, are not in the season totals), and fantasy points are not guessed.
"""
from __future__ import annotations

from typing import Any, Optional

SKATER_COLUMNS = [("GP", "gamesPlayed"), ("G", "goals"), ("A", "assists"), ("PTS", "points"), ("+/-", "plusMinus"),
                  ("PIM", "pim"), ("PPP", "powerPlayPoints"), ("SOG", "shots")]
GOALIE_COLUMNS = [("GP", "gamesPlayed"), ("W", "wins"), ("L", "losses"), ("OTL", "otLosses"),
                  ("GAA", "goalsAgainstAvg"), ("SV%", "savePctg"), ("SO", "shutouts")]


def _season_label(value: Any) -> Optional[str]:
    s = str(value or "")
    return f"{s[:4]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else None


def career_rows(raw: dict, is_goalie: bool) -> dict:
    """{"columns": [...], "rows": [{season, team, GP, G, ...}]} oldest season first; rows is [] when none are available."""
    spec = GOALIE_COLUMNS if is_goalie else SKATER_COLUMNS
    rows = []
    for st in (raw or {}).get("seasonTotals") or []:
        if st.get("leagueAbbrev") != "NHL" or st.get("gameTypeId") != 2:
            continue
        season = _season_label(st.get("season"))
        if not season:
            continue
        team = st.get("teamName") or {}
        row = {"season": season, "team": team.get("default") if isinstance(team, dict) else team}
        for label, key in spec:
            if st.get(key) is not None:
                row[label] = st[key]
        rows.append(row)
    rows.sort(key=lambda r: r["season"])
    return {"columns": [label for label, _ in spec], "rows": rows}
