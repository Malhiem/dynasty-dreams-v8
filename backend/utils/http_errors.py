"""Shared HTTP error mapping, wired into the app in server.py."""
from bson.errors import InvalidId
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse


async def invalid_id_handler(_request: Request, _exc: InvalidId) -> JSONResponse:
    """A malformed id in a URL or body is the caller's mistake: answer 400, never a 500."""
    return JSONResponse(status_code=400, content={"detail": "Invalid id"})


async def json_object(request: Request, not_an_object: str = "Request body must be a JSON object") -> dict:
    """The request body as a JSON object; anything else is a 400, not an unhandled error."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Request body must be valid JSON")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail=not_an_object)
    return body
