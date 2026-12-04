"""Is a matchup week ready to be scored and closed?

Closing a week writes its scores, so it must not happen while games are still
being played or collected. This
returns the reasons a week is not ready (empty list: ready).

Checks, in order:
  1. the week's last day has passed (Eastern, as NHL schedules are);
  2. the game catch-up has collected results through that day;
  3. no game recorded for those days is still unfinished;
A closed week is not final: later NHL corrections and commissioner adjustments
re-score it (see `matchup_rescore`), so the week does not wait for the
correction window.
Checks 2 and 3 apply only where the stats feed has run (the catch-up has a
cursor); a league with no `season_start_date` has no dates to judge, so it is
always ready.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional
from zoneinfo import ZoneInfo

from services.game_catchup import FINAL_STATES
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

    return out
