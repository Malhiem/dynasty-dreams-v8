"""Response deadlines for trades.

The team that sends (or counters, or edits) a trade picks how long the other
team has to answer. When the time runs out an unanswered trade expires.
"Indefinite" keeps the old behaviour of waiting for as long as it takes.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException

DEADLINE_OPTIONS = {
    "30m": timedelta(minutes=30),
    "1h": timedelta(hours=1),
    "2h": timedelta(hours=2),
    "4h": timedelta(hours=4),
    "6h": timedelta(hours=6),
    "12h": timedelta(hours=12),
    "1d": timedelta(days=1),
    "2d": timedelta(days=2),
    "3d": timedelta(days=3),
    "5d": timedelta(days=5),
    "1w": timedelta(weeks=1),
    "indefinite": None,
}
DEADLINE_LABELS = {
    "30m": "30 minutes", "1h": "1 hour", "2h": "2 hours", "4h": "4 hours", "6h": "6 hours",
    "12h": "12 hours", "1d": "1 day", "2d": "2 days", "3d": "3 days", "5d": "5 days",
    "1w": "1 week", "indefinite": "Indefinite",
}
# A trade only has a response clock while it is waiting on someone.
AWAITING_STATUSES = ("proposed", "pending_acceptance")


def deadline_fields(option: Optional[str], now: Optional[datetime] = None) -> dict:
    """Fields to store on a trade for the chosen option. Missing means indefinite."""
    key = "indefinite" if option in (None, "") else option
    if not isinstance(key, str) or key not in DEADLINE_OPTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid response deadline. Choose one of: {', '.join(DEADLINE_OPTIONS)}",
        )
    delta = DEADLINE_OPTIONS[key]
    now = now or datetime.now(timezone.utc)
    return {
        "response_deadline": key,
        "response_expires_at": (now + delta).isoformat() if delta else None,
    }


def is_overdue(trade: dict, now: Optional[datetime] = None) -> bool:
    if trade.get("status") not in AWAITING_STATUSES:
        return False
    raw = trade.get("response_expires_at")
    if not raw:
        return False
    try:
        expires = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= (now or datetime.now(timezone.utc))


async def expire_if_overdue(db, trade: dict) -> None:
    """Called before anyone answers a trade. If its time ran out, mark it
    expired (so the answer cannot go through) and refuse with a clear message."""
    if not is_overdue(trade):
        return
    await db.trades.update_one(
        {"_id": trade["_id"], "status": {"$in": list(AWAITING_STATUSES)}},
        {"$set": {"status": "expired", "expired_at": datetime.now(timezone.utc).isoformat(),
                  "expired_reason": "response_deadline"}},
    )
    raise HTTPException(status_code=400, detail="This trade expired because it was not answered in time")
