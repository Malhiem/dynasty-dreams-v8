"""A made-up or malformed id in a URL is answered with a client error on every route, never a server error.

The sweep calls every route that takes an id in its path, as a platform admin so that membership checks do not
hide the lookup, once with an id that does not exist and once with text that is not an id at all.
"""
import os
import re

import pytest
import requests

from security_http_fixtures import API_URL, security_db, security_users  # noqa: F401
from server import fastapi_app
from tests.access_matrix import all_operations, build
from utils.http_errors import invalid_id_handler

ADMIN = {"email": os.environ.get("ADMIN_EMAIL", "admin@e2e.dynastydreams.com"), "password": os.environ.get("ADMIN_PASSWORD", "e2e-admin-password")}
UNKNOWN, MALFORMED = "000000000000000000000001", "not-an-id"


def test_no_route_with_an_id_in_its_path_answers_a_made_up_or_malformed_id_with_a_server_error():
    token = requests.post(f"{API_URL}/api/auth/login", json=ADMIN, timeout=20).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    spec, crashes, calls = fastapi_app.openapi(), [], 0
    for method, path in all_operations(fastapi_app):
        names = re.findall(r"\{(\w+)\}", path)
        if not names:
            continue
        for value in (UNKNOWN, MALFORMED):
            url, kwargs = build(method, path, spec, {name: value for name in names})
            status = requests.request(method, API_URL + url, headers=headers, timeout=30, **kwargs).status_code
            calls += 1
            if status >= 500:
                crashes.append(f"{method:6} {path}  id={value}  answer={status}")
    assert calls > 300
    assert not crashes, f"{len(crashes)} routes crash on a bad id; they should answer 400 or 404:\n" + "\n".join(crashes)


def test_the_malformed_id_handler_answers_400_with_a_plain_message():
    import asyncio
    from bson.errors import InvalidId
    response = asyncio.new_event_loop().run_until_complete(invalid_id_handler(None, InvalidId("nope")))
    assert response.status_code == 400 and response.body == b'{"detail":"Invalid id"}'
