"""Recorded NHL responses for tests.

The JSON files in tests/fixtures/nhl are real responses from api-web.nhle.com and api.nhle.com/stats/rest captured on
2026-12-15 (long lists cut to a few entries, nothing else changed). `serve` makes every httpx.AsyncClient in the process
answer from a routing table instead of the network, so the worker code runs unchanged against real response shapes.
"""
import json
from pathlib import Path

import httpx

REAL_SYNC_CLIENT = httpx.Client
REAL_CLIENT = httpx.AsyncClient   # kept so a second `serve` in one test replaces the first instead of stacking on it
FIXTURES = Path(__file__).parent / "fixtures" / "nhl"


def recorded(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def serve(monkeypatch, routes, seen=None):
    """routes: {url substring: recorded file name | dict/list | int status | Exception | callable(request)}. First match wins; no match is a 404."""
    def handler(request):
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        for needle, answer in routes.items():
            if needle in url:
                if callable(answer):
                    answer = answer(request)
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, httpx.Response):
                    return answer
                if isinstance(answer, int):
                    return httpx.Response(answer)
                if isinstance(answer, str):
                    answer = recorded(answer)
                return httpx.Response(200, json=answer)
        return httpx.Response(404)

    class Recorded(REAL_CLIENT):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    class RecordedSync(REAL_SYNC_CLIENT):   # the nhlpy library makes its calls with a blocking client
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Recorded)
    monkeypatch.setattr(httpx, "Client", RecordedSync)
