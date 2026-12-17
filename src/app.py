"""Volunteer hub with Google sign-in, Scoutworks events and Drive uploads."""

import hashlib
import re
import time
from datetime import date as CalendarDate
from datetime import datetime
from pathlib import PurePosixPath
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator, model_validator

if __package__:
    from . import auth, captions, drive, group
else:
    import auth
    import captions
    import drive
    import group

app = FastAPI(openapi_url=None)
app.include_router(auth.router)
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_FILES = 500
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


class Photo(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=MAX_FILE_BYTES, strict=True)

    @field_validator("name")
    @classmethod
    def photo_name(cls, value):
        if any(ord(c) < 32 for c in value) or any(c in value for c in "/\\"):
            raise ValueError("Use a file name, not a path")
        if PurePosixPath(value).suffix.lower() not in drive.MIMES:
            raise ValueError("Choose JPEG, PNG, WebP, HEIC or HEIF photos")
        return value


def section_folder(names):
    names = set(names)
    if not names or "Whole Group" in names:
        return "Whole Group"
    ordered = [name for name in group.ALBUM_SECTIONS if name in names] + sorted(
        names.difference(group.ALBUM_SECTIONS)
    )
    return ", ".join(ordered[:-1]) + " and " + ordered[-1] if len(ordered) > 1 else ordered[0]


class NewAlbum(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    section: str = Field(min_length=1, max_length=120)
    year: int = Field(le=2100, strict=True)
    date: CalendarDate | None = None

    @field_validator("section")
    @classmethod
    def valid_section(cls, value):
        if value == "Whole Group":
            return value
        names = re.split(", | and ", value)
        if not set(names).issubset(group.ALBUM_SECTIONS) or len(set(names)) != len(names):
            raise ValueError("Choose one or more sections or Whole Group")
        return section_folder(names)

    @field_validator("name")
    @classmethod
    def album_text(cls, value):
        value = value.strip()
        if (
            not value
            or any(ord(c) < 32 or c in '/\\:*?"<>|' for c in value)
            or value in (".", "..")
            or value.endswith(".")
        ):
            raise ValueError("Use a name without path characters or a trailing full stop")
        return value

    @model_validator(mode="after")
    def valid_year(self):
        if self.year < group.FOUNDING_YEAR:
            raise ValueError("The album year predates the group")
        if self.date and self.date.year != self.year:
            raise ValueError("The album date and year must match")
        return self

    def check_date(self):
        today = datetime.now(LONDON).date()
        if self.year > today.year or (self.date and self.date > today):
            raise HTTPException(422, "Choose a date or year that isn't in the future.")


@app.post("/api/album-links")
async def share_album(album: NewAlbum, request: Request):
    _, user = drive.require(request)
    album.check_date()
    await drive.check_membership(request, user["sub"])
    row = await drive.idx.query(
        request,
        """
        INSERT INTO album_links(root,album) VALUES (?,?)
        ON CONFLICT(root,album) DO UPDATE SET album=excluded.album RETURNING id
    """,
        drive.root(request),
        album.model_dump_json(),
    )
    return {"id": row["id"]}


@app.post("/api/album-links/{link_id}")
async def shared_album(link_id: str, request: Request):
    drive.require(request)
    row = await drive.idx.query(
        request, "SELECT album FROM album_links WHERE root=? AND id=?", drive.root(request), link_id
    )
    if not row:
        raise HTTPException(404, "This album link is unavailable. Ask for a new link.")
    return NewAlbum.model_validate_json(row["album"])


class Batch(BaseModel):
    event_id: str | None = Field(default=None, min_length=1, max_length=100)
    album: NewAlbum | None = None
    existing: str | None = Field(default=None, max_length=4096)
    photos: list[Photo] = Field(min_length=1, max_length=MAX_FILES)

    @model_validator(mode="after")
    def destination_required(self):
        if sum(value is not None for value in (self.event_id, self.album, self.existing)) != 1:
            raise ValueError("Choose either an event or an album")
        return self


def folder_part(text):
    return re.sub(r'[\x00-\x1f/\\:*?"<>|]', "-", text).strip(" .")[:120] or "Untitled"


def event_destination(event):
    local_date = event.startsAt.astimezone(LONDON).date()
    section = section_folder(s.name for s in event.sections)
    return [
        "Photos",
        str(local_date.year),
        folder_part(section),
        f"{local_date.isoformat()} {folder_part(event.title)}",
    ]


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
        base, setting = drive.FOLDER_URL, "ARCHIVE_DRIVE_ID"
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
    uploads = drive.enabled(request, settings)
    return {
        "name": group.NAME,
        "short_name": group.SHORT_NAME,
        "links": group.LINKS if user and hub else {},
        "uploads_enabled": uploads,
        "login_enabled": bool(settings),
        "captions_enabled": uploads and all(captions.settings(request)),
        "user": user,
        "recheck": getattr(request.state, "recheck", False),
        "live_events_enabled": bool(user and auth.binding(request, "SCOUTWORKS_API_KEY")),
        "album_sections": [*group.ALBUM_SECTIONS, "Whole Group"],
        "founding_year": group.FOUNDING_YEAR,
        "max_files": MAX_FILES,
        "max_file_bytes": MAX_FILE_BYTES,
        "extensions": sorted(drive.MIMES),
    }


@app.get("/api/events")
async def events(request: Request, year: EventYear):
    items = await events_for(year, request)
    return {"events": items}


@app.post("/api/album-matches")
async def album_matches(request: Request, day: CalendarDate):
    config, user = drive.require(request)
    now = datetime.now(LONDON)
    if day.year < group.FOUNDING_YEAR or day > now.date():
        raise HTTPException(422, "Choose a valid start date.")
    matches = {}
    unavailable = []
    try:
        for event in await events_for(day.year, request):
            if event.startsAt <= now and event.startsAt.astimezone(LONDON).date() == day:
                matches[f"live:{event.id}"] = {
                    "id": event.id,
                    "title": event.title,
                    "destination": event_destination(event),
                    "sections": [s.name for s in event.sections],
                }
    except HTTPException as exc:
        if exc.status_code < 500:
            raise
        unavailable.append("Scoutworks")
    try:
        albums = await drive.dated_albums(request, day.isoformat())
    except HTTPException as exc:
        if exc.status_code < 500:
            raise
        albums = []
        unavailable.append("Drive")
    for key, folder, path in albums:
        if key in matches or not key.startswith(("manual:", "live:")):
            continue
        ticket = auth.seal(
            {"sub": user["sub"], "root": drive.root(request), "folder": folder, "destination": path},
            config,
            "existing",
            3600,
        )
        matches[key] = {
            "existing": ticket,
            "title": path[-1][11:],
            "destination": path,
            "sections": re.split(", | and ", path[2]),
        }
    return {"matches": list(matches.values()), "unavailable": unavailable}


class UploadFile(BaseModel):
    album: str = Field(max_length=4096)
    photo: Photo
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    original_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    index: int = Field(default=0, ge=0, lt=MAX_FILES, strict=True)
    caption: str | None = Field(default=None, max_length=80)
    preview: str | None = Field(default=None, max_length=200000)


class UploadReceipt(BaseModel):
    receipt: str = Field(max_length=4096)


class UploadRecovery(BaseModel):
    recovery: str = Field(min_length=1, max_length=16384)


@app.post("/api/uploads/batch")
async def create_upload_batch(batch: Batch, request: Request, event_year: EventYear | None = None):
    config, user = drive.require(request)
    if batch.existing is not None:
        _, existing = drive.read_ticket(request, batch.existing, "existing")
        folder = existing["folder"]
        path = existing["destination"]
    elif batch.event_id is not None:
        if event_year is None:
            raise HTTPException(422, "Choose an event year.")
        event = next((e for e in await events_for(event_year, request) if e.id == batch.event_id), None)
        if event is None:
            raise HTTPException(404, "That event is no longer available. Choose an event again.")
        if event.startsAt > datetime.now(LONDON):
            raise HTTPException(422, "This event hasn't started yet. You can upload photos once it begins.")
        path = event_destination(event)
        album_key = f"live:{event.id}"
    else:
        album = batch.album
        album.check_date()
        label = f"{album.date.isoformat()} {album.name}" if album.date else album.name
        path = ["Photos", str(album.year), album.section, label]
        album_key = "manual:" + hashlib.sha256("\0".join(path).encode()).hexdigest()

    await drive.check_membership(request, user["sub"])
    await drive.idx.require_index(request, drive.root(request))
    if batch.existing is None:
        folder = await drive.album(request, path[1:], album_key)
    first = await drive.reserve_numbers(request, folder, len(batch.photos))
    if batch.album:
        stamp = batch.album.date.isoformat() if batch.album.date else str(batch.album.year)
        title = batch.album.name
    else:
        stamp, title = path[-1][:10], path[-1][11:]
    prefix = stamp + "_" + re.sub(r"[^\w-]+", "-", title).strip("-")
    ticket = auth.seal(
        {
            "sub": user["sub"],
            "root": drive.root(request),
            "folder": folder,
            "prefix": prefix,
            "first": first,
            "count": len(batch.photos),
        },
        config,
        "album",
        drive.RECOVERY_SECONDS,
    )
    return {"album": ticket, "access": drive.upload_access(config, ticket, user["sub"], folder)}


class ResumeBatch(BaseModel):
    album: str = Field(max_length=4096)


@app.post("/api/uploads/resume")
async def resume_batch(body: ResumeBatch, request: Request):
    config, data = drive.read_ticket(request, body.album, "album")
    await drive.check_membership(request, data["sub"])
    return {"access": drive.upload_access(config, body.album, data["sub"], data["folder"])}


@app.post("/api/uploads/start")
async def start_upload(body: UploadFile, request: Request):
    return await drive.start_file(request, body)


@app.post("/api/uploads/complete")
async def complete_upload(body: UploadReceipt, request: Request):
    return await drive.complete(request, body.receipt)


@app.post("/api/uploads/recover")
async def recover_upload(body: UploadRecovery, request: Request):
    return await drive.recover(request, body.recovery)


@app.post("/api/uploads/move")
async def move_upload(body: UploadReceipt, request: Request):
    return await drive.move_photo(request, body.receipt)
