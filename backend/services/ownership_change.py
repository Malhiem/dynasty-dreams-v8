"""Change in a player's across-DynaStats ownership over a chosen window.

"Across DynaStats" is the share of every team on the platform that rosters the player. The daily snapshot worker
(ownership_snapshot_worker.py) stores that figure per player per day; this compares today's figure with the one from
the start of the window. The change is in percentage points: 12.5% -> 20% is +7.5.

A window with no snapshot near its start has no honest answer, so the change is None (the apps show "—") instead of a
guess. Only the platform-wide figure is stored, so nothing here reveals any one league's rosters.
"""
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException

WINDOWS = ("7", "14", "30", "60", "season")
DEFAULT_WINDOW = "14"

# A snapshot this many days either side of the window start still counts as "the start" (a missed day or two is fine).
START_TOLERANCE_DAYS = 3


def parse_window(raw: Optional[str]) -> str:
    """The requested window, defaulting to 14 days. 422 for anything not offered."""
    if raw is None or str(raw).strip() == "":
        return DEFAULT_WINDOW
    value = str(raw).strip().lower()
    if value not in WINDOWS:
        raise HTTPException(status_code=422, detail=f"window must be one of {', '.join(WINDOWS)}")
    return value


def season_start(league: Optional[dict], today: date) -> date:
    """The league's season start if it has one, else October 1 of the current NHL season."""
    raw = (league or {}).get("season_start_date")
    if raw:
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            pass
    year = today.year if today.month >= 10 else today.year - 1
    return date(year, 10, 1)


async def baseline(db, window: str, league: Optional[dict] = None, now: Optional[datetime] = None) -> dict:
    """Which day's snapshot to compare with: {"date": "YYYY-MM-DD" | None, "earliest": "YYYY-MM-DD" | None}.

    `date` is None when there is no snapshot close enough to the start of the window; `earliest` is the first day we
    have any snapshot for, so the apps can say how long until the window fills.
    """
    today = (now or datetime.now(timezone.utc)).date()
    first = await db.ownership_snapshots.find_one({}, {"snapshot_date": 1}, sort=[("snapshot_date", 1)])
    earliest = first["snapshot_date"] if first else None
    if not earliest:
        return {"date": None, "earliest": None}

    tol = timedelta(days=START_TOLERANCE_DAYS)
    if window == "season":
        start = season_start(league, today)
        row = await db.ownership_snapshots.find_one(
            {"snapshot_date": {"$gte": (start - tol).isoformat()}}, {"snapshot_date": 1}, sort=[("snapshot_date", 1)])
        # Counts only if it is really from the start of the season, not whenever we happened to begin recording.
        ok = row and row["snapshot_date"] <= (start + timedelta(days=7)).isoformat()
    else:
        start = today - timedelta(days=int(window))
        row = await db.ownership_snapshots.find_one(
            {"snapshot_date": {"$lte": start.isoformat(), "$gte": (start - tol).isoformat()}},
            {"snapshot_date": 1}, sort=[("snapshot_date", -1)])
        ok = bool(row)
    return {"date": row["snapshot_date"] if ok else None, "earliest": earliest}


async def changes(db, player_ids: list[str], current: dict[str, float], window: str,
                  league: Optional[dict] = None, now: Optional[datetime] = None) -> dict:
    """{"window", "baseline_date", "earliest_date", "by_player": {pid: points | None}} for the given players.

    `current` is each player's across-DynaStats % right now; a player with no snapshot on the baseline day (new to the
    database) has no change either.
    """
    base = await baseline(db, window, league, now)
    by_player: dict[str, Optional[float]] = {pid: None for pid in player_ids}
    if base["date"] and player_ids:
        async for row in db.ownership_snapshots.find(
                {"snapshot_date": base["date"], "player_id": {"$in": player_ids}}, {"player_id": 1, "global_pct": 1}):
            pid = str(row["player_id"])
            if pid in current:
                by_player[pid] = round(float(current[pid]) - float(row.get("global_pct") or 0), 1)
    return {"window": window, "baseline_date": base["date"], "earliest_date": base["earliest"], "by_player": by_player}
