import hashlib
import json
import re
import time
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator

from . import auth, http
from .config import binding
from .group import group

app = FastAPI(openapi_url=None)
app.include_router(auth.router)
api = APIRouter(prefix="/api", dependencies=[Depends(auth.require_user)])
LONDON = ZoneInfo("Europe/London")
EventYear = Annotated[int, Query(ge=group.founding_year, le=2100)]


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


async def fetch_events(url, key):
    headers = {"Authorization": f"Bearer {key}"}
    response = await http.request(url, headers=headers)
    if response.status == 429:
        raise HTTPException(503, "Scoutworks is busy. Try again in a minute.", headers={"Retry-After": "60"})
    if response.status in (401, 403):
        raise HTTPException(
            503, "Scoutworks access needs attention. Check the API key and its events:read permission."
        )
    if response.status != 200:
        raise HTTPException(502, "Scoutworks is unavailable. Please try again later.")
    return json.loads(response.body)


_events_cache = {}


async def events_for(year, request):
    key = binding(request, "SCOUTWORKS_API_KEY")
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
                f"https://api.scoutworks.app/api/v1/events?{urlencode(params)}", key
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
    request.state.session = None
    response = await call_next(request)
    session: auth.Session | None = request.state.session
    if response.status_code < 400 and session and session.renewal_claims:
        auth.set_signed_cookie(response, session.config, "session", session.renewal_claims)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@api.get("/links/{link}")
async def volunteer_link(request: Request, link: str):
    if link == "archive":
        base, setting = "https://drive.google.com/drive/folders/", "GOOGLE_DRIVE_ARCHIVE_ID"
    elif link == "incident":
        base, setting = "https://forms.gle/", "GROUP_INCIDENT_FORM_ID"
    elif link == "activity":
        base, setting = "https://forms.gle/", "ACTIVITY_NOTIFICATION_FORM_ID"
    else:
        raise HTTPException(404, "Unknown link.")
    target = binding(request, setting)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", target):
        raise HTTPException(503, "This link isn't configured.")
    return RedirectResponse(base + target)


@app.get("/api/config")
async def config(request: Request, hub: bool = False):
    session = auth.load_session(request)
    request.state.session = session
    return {
        "name": group.name,
        "links": group.links if session.user and hub else {},
        "user": session.user,
        "requires_reauthentication": session.requires_reauthentication,
        "live_events_enabled": bool(session.user and binding(request, "SCOUTWORKS_API_KEY")),
    }


@api.get("/events")
async def events(request: Request, year: EventYear):
    items = await events_for(year, request)
    return {"events": items}


app.include_router(api)
