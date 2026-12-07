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


async def restore_settings_change(db, league_id: str, entry_id: str, actor: dict, allowed: set, through: bool = False) -> dict:
    """Put recorded changes back: every field returns to the value it had before.

    `through=False` undoes just this change; `through=True` goes back to how the league was before it, undoing
    this change and every later one, newest first, so a league that changed format (or anything else) several
    times can be taken back across all of those versions. A field whose current value is not the one the history
    says it should be (it was changed outside the history, or a step could not be undone) is left alone and
    reported, so a restore never overwrites a newer decision by accident. The restore is itself recorded, so it
    can be undone the same way. Returns {"restored": [...], "skipped": [...], "versions": n}."""
    from bson import ObjectId
    try:
        oid = ObjectId(entry_id)
    except Exception:
        raise RestoreError(404, "Settings change not found")
    entry = await db.league_settings_history.find_one({"_id": oid, "league_id": league_id})
    if not entry:
        raise RestoreError(404, "Settings change not found")
    if entry.get("restored_at") and not through:
        raise RestoreError(409, "This change was already restored")
    league = await db.leagues.find_one({"_id": ObjectId(league_id)})
    if not league:
        raise RestoreError(404, "League not found")

    if through:
        steps = await db.league_settings_history.find(
            {"league_id": league_id, "changed_at": {"$gte": entry["changed_at"]}}).sort([("changed_at", -1), ("_id", -1)]).to_list(500)
    else:
        steps = [entry]
    current, skipped = dict(league), []
    touched = {}
    for step in steps:
        for field, change in (step.get("changes") or {}).items():
            if field not in allowed:
                skipped.append({"field": field, "reason": "not a restorable setting"})
            elif current.get(field) != change.get("to"):
                skipped.append({"field": field, "reason": "changed again since", "current": current.get(field)})
            else:
                touched.setdefault(field, league.get(field))
                if change.get("from") is None:
                    current.pop(field, None)
                else:
                    current[field] = change["from"]
    undone = {f: {"from": was, "to": current.get(f)} for f, was in touched.items() if was != current.get(f)}
    if not undone:
        raise RestoreError(409, "Nothing to restore: every setting in this change has been changed again since")

    sets = {f: v["to"] for f, v in undone.items() if v["to"] is not None}
    unsets = {f: "" for f, v in undone.items() if v["to"] is None}
    update = {**({"$set": sets} if sets else {}), **({"$unset": unsets} if unsets else {})}
    await db.leagues.update_one({"_id": league["_id"]}, update)
    if sets.get("scoring_format") in ("h2h-categories", "h2h-each"):
        from services.category_record import rebuild_category_record
        await rebuild_category_record(db, league_id)
    await record_settings_change(db, league_id, actor, "site_admin", undone,
                                 extra={"restores": entry_id, "restored_versions": len(steps)})
    now = datetime.now(timezone.utc)
    await db.league_settings_history.update_many({"_id": {"$in": [x["_id"] for x in steps]}, "restored_at": {"$exists": False}}, {"$set": {
        "restored_at": now, "restored_by": actor.get("_id"), "restored_by_name": actor.get("name") or actor.get("email")}})
    await db.audit_log.insert_one({
        "league_id": league_id, "actor_id": actor.get("_id"), "actor_name": actor.get("name") or actor.get("email"),
        "action": "league_settings_restored", "role": "site_admin", "diff": undone, "created_at": now})
    return {"restored": sorted(undone), "skipped": skipped, "versions": len(steps)}
