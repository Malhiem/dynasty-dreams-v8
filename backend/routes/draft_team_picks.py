"""Per-team draft picks — the picks a team currently owns.

Split out of `draft_inspection.py` to keep that module under the draft-module
line cap. Powers the Roster page's Draft Picks section and the pick provenance
chips. See `server.py` wiring.
"""
from __future__ import annotations

from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, HTTPException, Request

router = APIRouter()
_deps: dict = {}


def setup(deps: dict) -> None:
    _deps.update(deps)


def _db(): return _deps["db"]


# Iter 166 — Per-team draft picks (currently owned). Powers the
# Roster page's Draft Picks section + the team's pick provenance chips.
@router.get("/teams/{team_id}/draft-picks")
async def get_team_draft_picks(team_id: str, request: Request, year: Optional[int] = None):
    """Return every pick currently owned by this team.

    A pick is considered "currently owned" when its `current_team_id`
    matches the requested team_id — regardless of who held the slot
    originally. Each pick carries its full `trade_history` so the
    front-end can render the provenance chain.

    Iter 228o — Each pick is decorated with `draft_id` + `draft_name`
    so the Roster page can group picks by parent draft (e.g. "TFHL
    Inaugural Draft" vs "TFHL 2026 Entry Draft") instead of just by
    calendar year. Mapping prefers an explicit `pick.draft_id` field
    (set on newly-seeded picks), then falls back to matching the pick's
    `(league_id, year)` against the league's drafts collection.
    """
    db = _db()
    # SEC-002 — auth + league-membership guard
    get_current_user = _deps["get_current_user"]
    user = await get_current_user(request)
    team = await db.teams.find_one({"_id": ObjectId(team_id)}, {"league_id": 1})
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    from routes.league_guards import require_league_member
    await require_league_member(db, user, team.get("league_id") or "")
    query = {"current_team_id": team_id}
    if year:
        query["year"] = int(year)
    picks = await db.draft_picks.find(query).sort([("year", 1), ("round", 1)]).to_list(1000)

    # ─── Build a year → (draft_id, draft_name) lookup for fallback ────
    league_ids = list({p.get("league_id") for p in picks if p.get("league_id")})
    drafts_by_year: dict = {}     # (league_id, year) → (draft_id, name)
    drafts_by_id: dict = {}       # draft_id → name
    drafts_meta_by_id: dict = {}  # draft_id → {name, scheduled_time}
    if league_ids:
        all_drafts = await db.drafts.find(
            {"league_id": {"$in": league_ids},
             "status": {"$ne": "archived"}},
            {"_id": 1, "league_id": 1, "name": 1, "scheduled_time": 1,
             "season": 1, "draft_type": 1},
        ).to_list(500)
        for d in all_drafts:
            did = str(d["_id"])
            name = d.get("name") or "Untitled Draft"
            drafts_by_id[did] = name
            # Iter 228s — also stash scheduled_time for chronological sort.
            drafts_meta_by_id[did] = {
                "name": name,
                "scheduled_time": d.get("scheduled_time"),
            }
            # Derive year for the draft
            yr = None
            sched = d.get("scheduled_time")
            if sched:
                try:
                    yr = int(str(sched)[:4])
                except Exception:
                    pass
            if yr is None and d.get("season"):
                try:
                    yr = int(str(d["season"]).split("-")[0])
                except Exception:
                    pass
            if yr is not None:
                key = (d["league_id"], yr)
                if key not in drafts_by_year:
                    drafts_by_year[key] = (did, name)

    for p in picks:
        p["_id"] = str(p["_id"])
        explicit_did = p.get("draft_id")
        if explicit_did and explicit_did in drafts_by_id:
            p["draft_name"] = drafts_by_id[explicit_did]
            p["draft_scheduled_time"] = (drafts_meta_by_id.get(explicit_did) or {}).get("scheduled_time")
        else:
            key = (p.get("league_id"), int(p.get("year") or 0))
            mapped = drafts_by_year.get(key)
            if mapped:
                p["draft_id"] = mapped[0]
                p["draft_name"] = mapped[1]
                p["draft_scheduled_time"] = (drafts_meta_by_id.get(mapped[0]) or {}).get("scheduled_time")
            else:
                p["draft_name"] = f"{p.get('year') or 'Unknown'} Draft"
                p["draft_scheduled_time"] = None

    return {"team_id": team_id, "year": year, "picks": picks}
