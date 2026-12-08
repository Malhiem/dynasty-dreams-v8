"""Who counts as which kind of admin, and how the first admin account comes to exist."""
from __future__ import annotations

TIER_RANK = {"user": 0, "moderator": 1, "admin": 2, "senior_admin": 3}


def admin_tier(user: dict | None) -> str:
    """The user's permission tier. An account with no tier set falls back on its legacy role
    (role=admin is a senior_admin), the same rule the admin user actions use."""
    user = user or {}
    tier = user.get("permission_tier")
    if tier in TIER_RANK:
        return tier
    return {"admin": "senior_admin", "moderator": "moderator"}.get(user.get("role"), "user")


def has_tier(user: dict | None, minimum: str) -> bool:
    return TIER_RANK[admin_tier(user)] >= TIER_RANK[minimum]


async def senior_admin_count(db) -> int:
    """Active senior admins."""
    query = {"is_active": {"$ne": False}, "status": {"$ne": "deleted"}, "$or": [
        {"permission_tier": "senior_admin"},
        {"role": "admin", "permission_tier": {"$in": [None, ""]}},
        {"role": "admin", "permission_tier": {"$exists": False}}]}
    return await db.users.count_documents(query)


def bootstrap_admin_action(account_exists: bool, senior_admin_exists: bool, e2e_mode: bool) -> str:
    """What startup does with the ADMIN_EMAIL / ADMIN_PASSWORD account: "create", "reset" or "skip".

    It is a one-time bootstrap. It creates the account only while no senior admin exists, and it never
    overwrites an existing account's password (that would let anyone who can edit the environment take the
    account over, and would stop the password being changed in the app). Only the disposable E2E stack, whose
    tests log in with the environment password, keeps the old reset-on-start behaviour."""
    if account_exists:
        return "reset" if e2e_mode else "skip"
    return "skip" if senior_admin_exists else "create"
