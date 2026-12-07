"""Previous league settings, kept for 30 days so support can undo a change if the league asks.

Every successful league settings update stores what each changed field was and became. The records expire on
their own (TTL index); only site admins can read them (routes/admin.py).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

RETENTION_DAYS = 30
_indexed = False


async def record_settings_change(db, league_id: str, actor: dict, role: str, diff: dict) -> None:
    global _indexed
    if not diff:
        return
    if not _indexed:
        await db.league_settings_history.create_index("expires_at", expireAfterSeconds=0)
        await db.league_settings_history.create_index([("league_id", 1), ("changed_at", -1)])
        _indexed = True
    now = datetime.now(timezone.utc)
    await db.league_settings_history.insert_one({
        "league_id": league_id,
        "changed_by": actor.get("_id"),
        "changed_by_name": actor.get("name") or actor.get("email") or "Unknown",
        "role": role,
        "changes": diff,                      # {field: {"from": previous, "to": new}}
        "changed_at": now,
        "expires_at": now + timedelta(days=RETENTION_DAYS),
    })


async def list_settings_history(db, league_id: str, limit: int = 100) -> list:
    rows = await db.league_settings_history.find({"league_id": league_id}).sort("changed_at", -1).to_list(limit)
    return [{"id": str(r["_id"]), "league_id": r["league_id"], "changed_by": r.get("changed_by"),
             "changed_by_name": r.get("changed_by_name"), "role": r.get("role"), "changes": r.get("changes", {}),
             "changed_at": r["changed_at"].isoformat(), "expires_at": r["expires_at"].isoformat()} for r in rows]
