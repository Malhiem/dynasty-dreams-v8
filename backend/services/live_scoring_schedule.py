"""When the live scoring worker should look at the NHL API again.

The worker used to poll every 60 seconds all year and re-fetch every finished game on each poll. Now it polls
every minute only while a game is on or about to start, sleeps until shortly before the next puck drop
otherwise, and looks at a finished game again every 3 hours for 24 hours, which picks up the next-day stat
corrections, then stops.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

FAST_POLL_SEC = 60                       # a game is on, about to start, or just starting
IDLE_POLL_SEC = 30 * 60                  # nothing on: look at the schedule twice an hour
START_LEAD = timedelta(minutes=10)       # begin fast polling this long before the first game starts
IN_PLAY_STATES = {"PRE", "LIVE", "CRIT"}
FINISHED_STATES = {"FINAL", "OFF"}
FINISHED_RECHECK = timedelta(hours=3)    # how often a finished game is fetched again
FINISHED_WINDOW = timedelta(hours=24)    # for how long after it ended
TYPICAL_GAME_LENGTH = timedelta(hours=4)  # bounds "when it ended" for a game first seen long after it finished


def game_start(game: Dict[str, Any]) -> Optional[datetime]:
    """The scheduled start of a game from the NHL schedule, in UTC, or None when missing or unreadable."""
    raw = game.get("startTimeUTC")
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def next_poll_delay(games: Iterable[Dict[str, Any]], now: datetime) -> int:
    """Seconds to wait before the next poll, given today's schedule."""
    delay = IDLE_POLL_SEC
    for game in games:
        if game.get("gameState") in IN_PLAY_STATES:
            return FAST_POLL_SEC
        if game.get("gameState") in FINISHED_STATES:
            continue
        start = game_start(game)
        if start is None:
            continue
        until_fast = (start - START_LEAD - now).total_seconds()
        delay = min(delay, max(FAST_POLL_SEC, int(until_fast)))
    return delay


def first_final_time(game: Dict[str, Any], now: datetime) -> datetime:
    """When a finished game is taken to have ended: now, but never later than start plus a typical game length."""
    start = game_start(game)
    return min(now, start + TYPICAL_GAME_LENGTH) if start else now


def should_refetch_finished(record: Optional[Dict[str, Any]], now: datetime) -> bool:
    """True when a finished game's boxscore is due: never fetched, or inside its 24 hours and 3 hours since the last fetch."""
    if not record:
        return True
    ended = _aware(record.get("first_final_at"))
    last = _aware(record.get("last_checked_at"))
    if ended is None or last is None:
        return True
    if now - ended >= FINISHED_WINDOW:
        return False
    return now - last >= FINISHED_RECHECK


def _aware(value) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return None
