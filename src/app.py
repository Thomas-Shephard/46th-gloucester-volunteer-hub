import hashlib
import re
import time
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

if __package__:
    from . import auth, group
else:
    import auth
    import group

app = FastAPI(openapi_url=None)
app.include_router(auth.router)
LONDON = ZoneInfo("Europe/London")
EventYear = Annotated[int, Query(ge=group.FOUNDING_YEAR, le=2100)]


class Section(BaseModel):
    name: str = Field(min_length=1, max_length=300)


class Event(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=500)
    startsAt: datetime
    endsAt: datetime | None = None
    sections: list[Section]

    @field_validator("startsAt", "endsAt")
    @classmethod
    def timezone_required(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError("An event timestamp must include its timezone")
        return value


async def fetch_events(url, request, key):
    headers = {"Authorization": f"Bearer {key}"}
    if "env" in request.scope:
        from js import AbortSignal, fetch
        from pyodide.ffi import to_js

        response = await fetch(url, headers=to_js(headers), signal=AbortSignal.timeout(15000))
        status = response.status
        body = await response.text()
        import json

        data = json.loads(body) if status == 200 else None
    else:
        import httpx

        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(url, headers=headers)
            status = response.status_code
            data = response.json() if status == 200 else None
    if status == 429:
        raise HTTPException(503, "Scoutworks is busy. Try again in a minute.", headers={"Retry-After": "60"})
    if status in (401, 403):
        raise HTTPException(
            503, "Scoutworks access needs attention. Check the API key and its events:read permission."
        )
    if status != 200:
        raise HTTPException(502, "Scoutworks is unavailable. Please try again later.")
    return data


_events_cache = {}


async def events_for(year, request):
    key = auth.binding(request, "SCOUTWORKS_API_KEY")
    if not key:
        raise HTTPException(503, "Scoutworks events are unavailable. Contact a group admin.")
    cache_key = (year, hashlib.sha256(key.encode()).digest())
    cached = _events_cache.get(cache_key)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    from urllib.parse import urlencode

    params = {
        "limit": 200,
        "status": "published",
        "from": datetime(year, 1, 1, tzinfo=LONDON).isoformat(),
        "to": datetime(year + 1, 1, 1, tzinfo=LONDON).isoformat(),
    }
    events, cursors = {}, set()
    try:
        # Bound upstream calls even if Scoutworks keeps issuing new cursors.
        for _ in range(20):
            data = await fetch_events(
                f"https://api.scoutworks.app/api/v1/events?{urlencode(params)}", request, key
            )
            for raw in data["data"]:
                event = Event.model_validate(raw)
                events[event.id] = event
            cursor = data["nextCursor"]
            if cursor is None:
                result = sorted(events.values(), key=lambda e: e.startsAt, reverse=True)
                if len(_events_cache) >= 4:
                    _events_cache.clear()
                _events_cache[cache_key] = (time.monotonic() + 300, result)
                return result
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                break
            cursors.add(cursor)
            params["cursor"] = cursor
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, "Could not read Scoutworks events. Please try again later.") from exc
    raise HTTPException(502, "Scoutworks returned an incomplete event list. Please try again later.")


@app.middleware("http")
async def response_headers(request, call_next):
    try:
        path = request.url.path
        if path.startswith("/api/") and not path.startswith("/api/auth/"):
            config = auth.settings(request)
            request.state.config = config
            if config:
                auth.load_session(request, config)
            if path != "/api/config":
                if not getattr(request.state, "user", None):
                    raise HTTPException(401, "Sign in with an approved Google account to continue.")
                if request.method not in ("GET", "HEAD", "OPTIONS"):
                    auth.check_origin(request, config)
        response = await call_next(request)
        if getattr(request.state, "renew", None):
            auth.set_cookie(response, config, "session", request.state.renew, auth.SESSION_AGE)
    except HTTPException as exc:
        response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/links/{link}")
async def volunteer_link(request: Request, link: str):
    if link == "archive":
        base, setting = "https://drive.google.com/drive/folders/", "ARCHIVE_DRIVE_ID"
    elif link == "incident":
        base, setting = "https://forms.gle/", "GROUP_INCIDENT_ID"
    elif link == "activity":
        base, setting = "https://forms.gle/", "ACTIVITY_FORM_ID"
    else:
        raise HTTPException(404, "Unknown link.")
    target = auth.binding(request, setting)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", target):
        raise HTTPException(503, "This link isn't configured.")
    return RedirectResponse(base + target)


@app.get("/api/config")
async def config(request: Request, hub: bool = False):
    settings = request.state.config
    user = getattr(request.state, "user", None)
    return {
        "name": group.NAME,
        "short_name": group.SHORT_NAME,
        "links": group.LINKS if user and hub else {},
        "login_enabled": bool(settings),
        "user": user,
        "recheck": getattr(request.state, "recheck", False),
        "live_events_enabled": bool(user and auth.binding(request, "SCOUTWORKS_API_KEY")),
    }


@app.get("/api/events")
async def events(request: Request, year: EventYear):
    items = await events_for(year, request)
    return {"events": items}
