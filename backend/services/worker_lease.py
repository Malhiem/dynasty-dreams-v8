"""A small lease so a background job runs on one API replica at a time.

Each job name has one document in `worker_leases`. A replica takes the lease
with a single atomic update; while another replica holds it (and it has not
expired) the update matches nothing and the insert that follows hits the
`_id` index, so exactly one caller wins. The lease also remembers when the job
last finished, so replicas that wake a few minutes apart do not each run it
again within one interval. A crashed holder is not a problem: the lease expires.
"""
from __future__ import annotations

import logging
import os
import socket
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional

from pymongo.errors import DuplicateKeyError

logger = logging.getLogger("worker_lease")

COLLECTION = "worker_leases"
OWNER = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


async def acquire(db, name: str, *, ttl_sec: int, min_gap_sec: float = 0,
                  owner: Optional[str] = None, now: Optional[datetime] = None) -> bool:
    """True when this caller now holds the lease. False when someone else holds
    it, or the job finished less than `min_gap_sec` ago."""
    now = now or datetime.now(timezone.utc)
    owner = owner or OWNER
    free = {"$or": [{"expires_at": {"$lte": now}}, {"owner": owner, "running": False}]}
    gap = {"$or": [{"finished_at": {"$exists": False}}, {"finished_at": {"$lte": now - timedelta(seconds=min_gap_sec)}}]}
    try:
        res = await db[COLLECTION].update_one(
            {"_id": name, "$and": [free, gap]},
            {"$set": {"owner": owner, "running": True, "started_at": now,
                      "expires_at": now + timedelta(seconds=ttl_sec)}},
            upsert=True)
    except DuplicateKeyError:
        return False
    return bool(res.matched_count or res.upserted_id)


async def release(db, name: str, *, owner: Optional[str] = None, now: Optional[datetime] = None) -> None:
    now = now or datetime.now(timezone.utc)
    await db[COLLECTION].update_one(
        {"_id": name, "owner": owner or OWNER},
        {"$set": {"running": False, "finished_at": now, "expires_at": now}})


@asynccontextmanager
async def held(db, name: str, *, ttl_sec: int, min_gap_sec: float = 0):
    """`async with held(...) as ok:` — run the job only when `ok` is True."""
    ok = await acquire(db, name, ttl_sec=ttl_sec, min_gap_sec=min_gap_sec)
    try:
        yield ok
    finally:
        if ok:
            try:
                await release(db, name)
            except Exception as e:  # an unreleased lease just expires
                logger.warning("could not release lease %s: %s", name, e)
