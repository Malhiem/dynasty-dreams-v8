"""Access matrix generated from the route table: every route, as a signed-out caller and as a stranger.

The list of routes comes from the app itself and each request is built from the app's OpenAPI schema, so a
route added tomorrow is covered without anyone writing a test. The rule is default-deny:

* a signed-out caller must be refused (401/403) everywhere except `PUBLIC_TO_ANONYMOUS`;
* a signed-in user who is in none of the league's teams must be refused (401/403/404) everywhere except the
  public routes and `OUTSIDER_ALLOWED` (routes that only touch the caller's own account).

Requests carry the ids of a real private league, team and draft, so a 404 for a made-up id cannot stand in for
a refusal, and a 422 cannot hide a missing check (the request is valid). Anything outside the policy files is
reported as a gap with the answer it gave.

Runs only against the disposable stack (see security_http_fixtures.py).
"""
import pytest
import requests
from bson import ObjectId

from security_http_fixtures import API_URL, private_team, security_db, security_users  # noqa: F401
from server import fastapi_app
from tests.access_matrix import all_operations, build
from tests.access_policy import BODY_BUILT_BY_HAND, OUTSIDER_ALLOWED, PUBLIC_TO_ANONYMOUS

REFUSED_ANON = (401, 403)
REFUSED_OUTSIDER = (401, 403, 404)


def _op_key(method, path):
    return (method, path)


@pytest.fixture
def matrix(private_team, security_db, security_users):
    draft_id = str(security_db.drafts.insert_one({
        "league_id": private_team["league_id"], "status": "scheduled", "picks": []}).inserted_id)
    ids = {"league_id": private_team["league_id"], "team_id": private_team["id"], "draft_id": draft_id}
    try:
        yield {"ids": ids, "outsider": security_users(), "spec": fastapi_app.openapi()}
    finally:
        security_db.drafts.delete_one({"_id": ObjectId(draft_id)})


def _call(matrix, method, path, headers=None):
    url, kwargs = build(method, path, matrix["spec"], matrix["ids"])
    return requests.request(method, API_URL + url, headers=headers or {}, timeout=30, **kwargs).status_code


def test_every_route_refuses_a_signed_out_caller_unless_it_is_public(matrix):
    gaps = []
    for method, path in all_operations(fastapi_app):
        if (method, path) in PUBLIC_TO_ANONYMOUS:
            continue
        status = _call(matrix, method, path)
        if status not in REFUSED_ANON:
            gaps.append(f"{method:6} {path}  signed-out answer={status}")
    assert not gaps, (
        f"{len(gaps)} routes answer a signed-out caller. Protect them, or add them to PUBLIC_TO_ANONYMOUS "
        "in tests/access_policy.py with the reason:\n" + "\n".join(gaps))


def test_every_route_refuses_a_stranger_unless_it_only_touches_their_own_account(matrix):
    stranger = matrix["outsider"]["headers"]
    gaps = []
    for method, path in all_operations(fastapi_app):
        key = _op_key(method, path)
        if key in PUBLIC_TO_ANONYMOUS or key in OUTSIDER_ALLOWED or key in BODY_BUILT_BY_HAND:
            continue
        status = _call(matrix, method, path, stranger)
        if status not in REFUSED_OUTSIDER:
            gaps.append(f"{method:6} {path}  stranger answer={status}")
    assert not gaps, (
        f"{len(gaps)} routes answer a signed-in stranger to a private league. Check membership first, or add "
        "them to OUTSIDER_ALLOWED in tests/access_policy.py with the reason:\n" + "\n".join(gaps))


def test_policy_files_name_only_routes_that_exist():
    live = set(all_operations(fastapi_app))
    stale = sorted(k for k in (*PUBLIC_TO_ANONYMOUS, *OUTSIDER_ALLOWED, *BODY_BUILT_BY_HAND) if k not in live)
    assert not stale, f"access_policy.py lists routes that no longer exist: {stale}"


def test_the_matrix_really_covers_the_route_table():
    ops = all_operations(fastapi_app)
    assert len(ops) > 400, f"only {len(ops)} routes found; did the app stop loading its routers?"
    assert any(p.startswith("/api/admin/") for _, p in ops)
