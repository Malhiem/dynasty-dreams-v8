"""Minimum identity every player record must carry: a date of birth and the draft class he is/was eligible in.

A player is first draft-eligible in the year he turns 18 on or before September 15 (NHL Entry Draft eligibility:
"18 by September 15 of the draft year"), so the draft class follows from the birth date. The year he was actually
drafted, if he was, stays in `draft_year`; `draft_eligible_year` is the class he belonged to whether or not he was
selected. Every route that creates a player goes through `identity_fields`, so a record can't be added without them.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Optional

MIN_AGE, MAX_AGE = 14, 60


def normalize_dob(value: Any) -> Optional[str]:
    """`YYYY-MM-DD` for a date, datetime or ISO string; None when it can't be read as a plausible birth date."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, datetime):
            d = value.date()
        elif isinstance(value, date):
            d = value
        else:
            d = date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None
    today = datetime.now(timezone.utc).date()
    age = today.year - d.year - ((today.month, today.day) < (d.month, d.day))
    return d.isoformat() if MIN_AGE <= age <= MAX_AGE else None


def first_draft_eligible_year(dob: str) -> int:
    """The draft year a player is first eligible in: the year he turns 18, or the next one if his birthday falls
    after September 15."""
    d = date.fromisoformat(dob)
    return d.year + 18 + (1 if (d.month, d.day) > (9, 15) else 0)


def identity_fields(dob_value: Any) -> dict:
    """The identity fields to store for a new player; raises ValueError when the date of birth is missing/invalid.

    `birth_date` is the canonical field (the NHL sync writes it); `date_of_birth` is mirrored because the admin tools
    and de-duplication still read it.
    """
    dob = normalize_dob(dob_value)
    if dob is None:
        raise ValueError("date_of_birth is required (YYYY-MM-DD) and must be a plausible birth date")
    return {"birth_date": dob, "date_of_birth": dob, "draft_eligible_year": first_draft_eligible_year(dob)}
