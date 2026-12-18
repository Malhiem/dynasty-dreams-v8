"""Shared HTTP error mapping, wired into the app in server.py."""
from bson.errors import InvalidId
from fastapi import Request
from fastapi.responses import JSONResponse


async def invalid_id_handler(_request: Request, _exc: InvalidId) -> JSONResponse:
    """A malformed id in a URL or body is the caller's mistake: answer 400, never a 500."""
    return JSONResponse(status_code=400, content={"detail": "Invalid id"})
