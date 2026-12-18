"""A request body that is not valid JSON, or not a JSON object, is answered with a client error on every write route.

The sweep sends each POST, PUT and PATCH route a JSON array and then broken JSON, as a platform admin so that
permission checks do not hide the body handling.
"""
import os
import re

import requests

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401
from server import fastapi_app
from tests.access_matrix import all_operations, build
from utils.http_errors import json_object

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}
SKIP = {"/api/auth/login", "/api/webhook/stripe"}   # login would lock the account; the webhook answers 503 outside payments mode


def test_no_write_route_answers_a_broken_or_non_object_body_with_a_server_error():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    spec, crashes, calls = fastapi_app.openapi(), [], 0
    for method, path in all_operations(fastapi_app):
        if method not in ("POST", "PUT", "PATCH") or path in SKIP:
            continue
        ids = {name: "000000000000000000000001" for name in re.findall(r"\{(\w+)\}", path)}
        url, kwargs = build(method, path, spec, ids)
        kwargs = {k: v for k, v in kwargs.items() if k not in ("json", "files", "data")}
        for label, body in (("array", {"json": [1, 2, 3]}), ("broken", {"data": b"{not json"})):
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            status = requests.request(method, API_URL + url, headers=headers, timeout=30, **kwargs, **body).status_code
            calls += 1
            if status >= 500:
                crashes.append(f"{method:6} {path}  body={label}  answer={status}")
    assert calls > 300
    assert not crashes, f"{len(crashes)} write routes crash on a bad body; they should answer 400 or 422:\n" + "\n".join(crashes)


def test_the_body_reader_accepts_only_json_objects():
    import asyncio
    import pytest
    from fastapi import HTTPException

    class FakeRequest:
        def __init__(self, result):
            self.result = result

        async def json(self):
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    run = asyncio.new_event_loop().run_until_complete
    assert run(json_object(FakeRequest({"a": 1}))) == {"a": 1} and run(json_object(FakeRequest({}))) == {}
    for bad in ([1], "text", None, 5, ValueError("broken")):
        with pytest.raises(HTTPException) as refused:
            run(json_object(FakeRequest(bad)))
        assert refused.value.status_code == 400
