"""Is a matchup week ready to be scored and closed?

Closing a week writes its scores once and they are never recomputed, so it must
not happen while games are still being played, collected or corrected. This
returns the reasons a week is not ready (empty list: ready).

Checks, in order:
  1. the week's last day has passed (Eastern, as NHL schedules are);
  2. the game catch-up has collected results through that day;
  3. no game recorded for those days is still unfinished;
  4. every finished game in the correction window has had its first re-read for
     NHL scoring corrections (see `game_catchup.recheck_recent`).
Checks 2 to 4 apply only where the stats feed has run (the catch-up has a
cursor); a league with no `season_start_date` has no dates to judge, so it is
always ready.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo

from services.game_catchup import FINAL_STATES, RECHECK_DAYS
from utils.scoring_roster import week_to_time_range


async def week_blockers(db, league: dict, week: int, now: Optional[datetime] = None) -> List[str]:
    start, end = week_to_time_range(league, week)
    if not start or not end:
        return []
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo("America/Toronto")).date()
    first, last = start.date(), (end - timedelta(days=1)).date()
    if today <= last:
        return [f"Week {week} runs through {last.isoformat()}; it can be closed after that day ends."]

    out: List[str] = []
    cursor = await db.system_state.find_one({"_id": "game_catchup"}, {"through": 1})
    if not cursor or not cursor.get("through"):
        return out                                    # stats feed not running here: nothing to wait for
    if cursor["through"] < last.isoformat():
        out.append(f"Game results are still being collected (through {cursor['through']}, need {last.isoformat()}).")

    days = {"$gte": first.isoformat(), "$lte": last.isoformat()}
    unfinished = await db.games.count_documents({"date": days, "state": {"$nin": list(FINAL_STATES)}})
    if unfinished:
        out.append(f"{unfinished} game(s) in this week are not finished yet.")

    window_start = (today - timedelta(days=RECHECK_DAYS)).isoformat()
    unchecked = await db.processed_games.count_documents({
        "state": "final",
        "date": {"$gte": max(days["$gte"], window_start), "$lte": days["$lte"]},
        "rechecks": {"$not": {"$gte": 1}},
    })
    if unchecked:
        out.append(f"{unchecked} finished game(s) are waiting for their stat-correction check (done within about 6 hours).")
    return out
