"""Previous league settings, kept for 30 days so support can undo a change if the league asks.

Every successful league settings update stores what each changed field was and became. The records expire on
their own (TTL index); only site admins can read them (routes/admin.py).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

RETENTION_DAYS = 30
_indexed = False


async def record_settings_change(db, league_id: str, actor: dict, role: str, diff: dict, extra: dict | None = None) -> None:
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
        **(extra or {}),
    })


async def list_settings_history(db, league_id: str, limit: int = 100) -> list:
    rows = await db.league_settings_history.find({"league_id": league_id}).sort("changed_at", -1).to_list(limit)
    return [{"id": str(r["_id"]), "league_id": r["league_id"], "changed_by": r.get("changed_by"),
             "changed_by_name": r.get("changed_by_name"), "role": r.get("role"), "changes": r.get("changes", {}),
             "changed_at": r["changed_at"].isoformat(), "expires_at": r["expires_at"].isoformat(),
             "restores": r.get("restores"),
             "restored_at": r["restored_at"].isoformat() if r.get("restored_at") else None,
             "restored_by_name": r.get("restored_by_name")} for r in rows]


class RestoreError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


async def restore_settings_change(db, league_id: str, entry_id: str, actor: dict, allowed: set) -> dict:
    """Put a recorded change back: every field it changed returns to its previous value.

    A field that was changed again afterwards (its value is no longer the one this change set) is
    left alone and reported, so a restore never overwrites a newer decision by accident. The restore is
    itself recorded, so it can be undone the same way. Returns {"restored": [...], "skipped": [...]}."""
    from bson import ObjectId
    try:
        oid = ObjectId(entry_id)
    except Exception:
        raise RestoreError(404, "Settings change not found")
    entry = await db.league_settings_history.find_one({"_id": oid, "league_id": league_id})
    if not entry:
        raise RestoreError(404, "Settings change not found")
    if entry.get("restored_at"):
        raise RestoreError(409, "This change was already restored")
    league = await db.leagues.find_one({"_id": ObjectId(league_id)})
    if not league:
        raise RestoreError(404, "League not found")

    sets, unsets, undone, skipped = {}, [], {}, []
    for field, change in (entry.get("changes") or {}).items():
        if field not in allowed:
            skipped.append({"field": field, "reason": "not a restorable setting"})
        elif league.get(field) != change.get("to"):
            skipped.append({"field": field, "reason": "changed again since", "current": league.get(field)})
        else:
            previous = change.get("from")
            if previous is None:
                unsets.append(field)
            else:
                sets[field] = previous
            undone[field] = {"from": change.get("to"), "to": previous}
    if not undone:
        raise RestoreError(409, "Nothing to restore: every setting in this change has been changed again since")

    update = {}
    if sets:
        update["$set"] = sets
    if unsets:
        update["$unset"] = {f: "" for f in unsets}
    await db.leagues.update_one({"_id": league["_id"]}, update)
    if sets.get("scoring_format") in ("h2h-categories", "h2h-each"):
        from services.category_record import rebuild_category_record
        await rebuild_category_record(db, league_id)
    await record_settings_change(db, league_id, actor, "site_admin", undone, extra={"restores": entry_id})
    now = datetime.now(timezone.utc)
    await db.league_settings_history.update_one({"_id": oid}, {"$set": {
        "restored_at": now, "restored_by": actor.get("_id"), "restored_by_name": actor.get("name") or actor.get("email")}})
    await db.audit_log.insert_one({
        "league_id": league_id, "actor_id": actor.get("_id"), "actor_name": actor.get("name") or actor.get("email"),
        "action": "league_settings_restored", "role": "site_admin", "diff": undone, "created_at": now})
    return {"restored": sorted(undone), "skipped": skipped}
