"""Router-wide membership check for every league-, team- or draft-scoped route.

Any API route with a `{league_id}`, `{team_id}` or `{draft_id}` path parameter
is refused unless the caller is logged in and belongs to the league it points
at. Running as a router dependency, it fires before request-body validation,
so a route can no longer answer an outsider with a validation error (or data)
because its own check sat after the body was parsed.

Routes keep their own, stricter rules (commissioner only, team owner only);
this is the floor under them. A route that must be reachable by non-members
goes in OPEN_TO_NON_MEMBERS with the reason.
"""
from bson import ObjectId
from fastapi import HTTPException, Request

from routes.league_guards import require_league_member

# (method, route template) -> why non-members may call it
OPEN_TO_NON_MEMBERS = {
    ("POST", "/api/leagues/{league_id}/join-public"): "a non-member joins a public league",
    ("GET", "/api/leagues/{league_id}"): "keeps its own public/private rule",
}


def make_scope_guard(get_db, get_current_user):
    async def _league_of(db, collection: str, raw_id: str, label: str) -> str:
        # A malformed id is a client error (400), as these routes always answered.
        try:
            oid = ObjectId(raw_id)
        except Exception:
            raise HTTPException(status_code=400, detail=f"Invalid {label.lower()} id")
        doc = await db[collection].find_one({"_id": oid}, {"league_id": 1})
        if not doc:
            raise HTTPException(status_code=404, detail=f"{label} not found")
        return doc.get("league_id") or ""

    async def guard(request: Request):
        params = request.path_params
        if not any(k in params for k in ("league_id", "team_id", "draft_id")):
            return
        route = request.scope.get("route")
        if route is not None and (request.method, route.path) in OPEN_TO_NON_MEMBERS:
            return
        # Platform admin tools act across leagues and carry their own admin check.
        if request.url.path.startswith("/api/admin/"):
            return
        user = await get_current_user(request)
        db = get_db()
        if "league_id" in params:
            league_id = params["league_id"]
        elif "team_id" in params:
            league_id = await _league_of(db, "teams", params["team_id"], "Team")
        else:
            league_id = await _league_of(db, "drafts", params["draft_id"], "Draft")
        await require_league_member(db, user, league_id)

    return guard
