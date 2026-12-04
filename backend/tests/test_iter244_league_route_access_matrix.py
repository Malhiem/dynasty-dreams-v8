"""Access matrix for every route scoped to a league, team or draft.

The route table is read from the app itself, so a new league-scoped route is
covered automatically. Each route is called against a private league as

* an anonymous caller        -> must be refused with 401/403
* a logged-in non-member     -> must be refused with 401/403/404

Anything else (a 2xx, but also a 400/422/5xx that shows the route looked at the
request before checking who is asking) is a gap. A route that is public on
purpose goes in PUBLIC_ROUTES with the reason, which keeps that decision
visible and reviewed.
"""
import os
import re
import uuid

import pytest
import requests
from bson import ObjectId
from fastapi.routing import APIRoute

from security_http_fixtures import API_URL, security_db, security_users, private_team  # noqa: F401
from routes.scope_guard import OPEN_TO_NON_MEMBERS
from server import fastapi_app

SCOPED = re.compile(r"\{(league_id|team_id|draft_id)\}")
UNKNOWN_ID = "000000000000000000000001"
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}

# Routes a non-member may reach on purpose (see routes/scope_guard.py). They keep
# their own rules, which the tests at the bottom check.
PUBLIC_ROUTES = OPEN_TO_NON_MEMBERS


def scoped_operations():
    ops = set()
    for route in fastapi_app.routes:
        if isinstance(route, APIRoute) and SCOPED.search(route.path):
            for method in route.methods & METHODS:
                ops.add((method, route.path))
    return sorted(ops)


def _url(path, ids):
    for name, value in ids.items():
        path = path.replace("{%s}" % name, value)
    return API_URL + re.sub(r"\{[^}]+\}", UNKNOWN_ID, path)


def _call(method, url, headers=None):
    body = {} if method != "GET" else None
    return requests.request(method, url, json=body, headers=headers or {}, timeout=30).status_code


@pytest.fixture
def matrix_world(private_team, security_db):
    draft_id = str(security_db.drafts.insert_one({
        "league_id": private_team["league_id"], "status": "scheduled", "picks": [],
    }).inserted_id)
    try:
        yield {"ids": {"league_id": private_team["league_id"], "team_id": private_team["id"], "draft_id": draft_id}}
    finally:
        security_db.drafts.delete_one({"_id": ObjectId(draft_id)})


def test_every_league_scoped_route_refuses_anonymous_and_non_members(matrix_world, security_users):
    outsider = security_users()
    gaps = []
    for method, path in scoped_operations():
        if (method, path) in PUBLIC_ROUTES:
            continue
        url = _url(path, matrix_world["ids"])
        anon = _call(method, url)
        out = _call(method, url, outsider["headers"])
        if anon not in (401, 403) or out not in (401, 403, 404):
            gaps.append(f"{method:6} {path}  anonymous={anon} outsider={out}")
    assert not gaps, f"{len(gaps)} league-scoped routes do not refuse non-members:\n" + "\n".join(gaps)


def test_the_guard_covers_every_scoped_route():
    """Routes under the API router all carry the guard dependency, so a route added
    with a league/team/draft id is protected without anyone remembering to."""
    unguarded = []
    for method, path in scoped_operations():
        route = next(r for r in fastapi_app.routes if isinstance(r, APIRoute) and r.path == path and method in r.methods)
        if not any(getattr(d.call, "__name__", "") == "guard" for d in route.dependant.dependencies):
            unguarded.append(f"{method} {path}")
    assert not unguarded, unguarded


def test_public_league_routes_keep_their_own_rules(private_team, security_users):
    lid, outsider = private_team["league_id"], security_users()
    # joining needs a login, and a private league refuses a non-member even when asked politely
    join = f"{API_URL}/api/leagues/{lid}/join-public"
    assert requests.post(join, json={"team_name": "x"}, timeout=20).status_code in (401, 403)
    assert requests.post(join, json={"team_name": "x"}, headers=outsider["headers"], timeout=20).status_code == 403
    # a private league's page is not shown to a non-member
    assert requests.get(f"{API_URL}/api/leagues/{lid}", headers=outsider["headers"], timeout=20).status_code in (403, 404)
    assert requests.get(f"{API_URL}/api/leagues/{lid}", headers=private_team["owner"]["headers"], timeout=20).status_code == 200
