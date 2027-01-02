import hashlib
import re
from collections.abc import Sequence
from datetime import date as CalendarDate
from datetime import datetime, time, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints, ValidationError, field_validator, model_validator

from .. import auth, scoutworks
from ..config import binding
from ..group import group
from ..scoutworks import LONDON
from . import drive, upload_index, uploads

router = APIRouter()
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 200
INVALID_FOLDER_CHARS = re.compile(r'[\x00-\x1f/\\:*?"<>|]')
Ticket = Annotated[str, Body(embed=True, min_length=1, max_length=4096)]


class NewAlbum(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    sections: list[str] = Field(min_length=1)
    year: int = Field(strict=True)
    date: CalendarDate | None = None
    end_date: CalendarDate | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("sections")
    @classmethod
    def validate_sections(cls, names: list[str]) -> list[str]:
        if names == ["Whole Group"]:
            return names
        sections = set(names)
        if len(sections) != len(names) or not sections.issubset(group.album_sections):
            raise ValueError("Choose one or more sections or Whole Group")
        return ordered_sections(sections)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if INVALID_FOLDER_CHARS.search(value) or value.endswith("."):
            raise ValueError("Use a name without path characters or a trailing full stop")
        return value

    @model_validator(mode="after")
    def validate_date(self):
        today = datetime.now(LONDON).date()
        if not group.founding_year <= self.year <= today.year:
            raise ValueError(f"Choose a year between {group.founding_year} and {today.year}")
        if not self.date and re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2} ", self.name):
            raise ValueError("Leave the date out of the event name")
        if self.date and self.date.year != self.year:
            raise ValueError("The album date and year must match")
        if self.date and self.date > today:
            raise ValueError("Choose a date that isn't in the future")
        if self.end_date and (not self.date or self.end_date < self.date):
            raise ValueError("Choose an end date on or after the start date")
        return self


class UploadBatch(BaseModel):
    event_id: str | None = Field(default=None, min_length=1, max_length=100)
    album: NewAlbum | None = None
    existing: str | None = Field(default=None, min_length=1, max_length=255)
    count: int = Field(gt=0, le=MAX_FILES, strict=True)

    @model_validator(mode="after")
    def destination_required(self):
        if sum(value is not None for value in (self.event_id, self.album, self.existing)) != 1:
            raise ValueError("Choose either an event or an album")
        return self


class StartUpload(BaseModel):
    album: str = Field(min_length=1, max_length=4096)
    size: int = Field(gt=0, le=MAX_FILE_BYTES, strict=True)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    original_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    index: int = Field(ge=0, lt=MAX_FILES, strict=True)


def ordered_sections(names: set[str]) -> list[str]:
    if not names or "Whole Group" in names:
        return ["Whole Group"]

    ordered = [name for name in group.album_sections if name in names]
    ordered.extend(sorted(names.difference(group.album_sections)))
    return ordered


def sanitise_folder_name(text: str) -> str:
    cleaned = INVALID_FOLDER_CHARS.sub("-", text).lstrip(" .")
    return cleaned[:120].rstrip(" .") or "Untitled"


def filename_prefix(stamp: CalendarDate | int, title: str) -> str:
    label = re.sub(r"\W+", "-", title).strip("-") or "Untitled"
    return f"{stamp}_{label}"


def event_destination(event: scoutworks.Event) -> drive.Album:
    day = event.startsAt.astimezone(LONDON).date()
    sections = ordered_sections({section.name for section in event.sections})
    end = event.endsAt.astimezone(LONDON).date() if event.endsAt else None
    return drive.Album(day.year, sections, day, sanitise_folder_name(event.title), end)


def manual_destination(album: NewAlbum):
    destination = drive.Album(album.year, album.sections, album.date, album.name, album.end_date)
    path = f"{album.year}/{destination.name}"
    key = "manual:" + hashlib.sha256(path.encode()).hexdigest()
    return destination, key


async def resolve_destination(
    request: Request, batch: UploadBatch, event_year: int | None, root: str
) -> tuple[str, str]:
    if batch.album:
        album, key = manual_destination(batch.album)
    elif event_year is None:
        raise HTTPException(422, "Choose an event year.")
    elif batch.existing:
        folders = await drive.event_folders(request, root, event_year)
        for key, folder in folders.items():
            if folder.id != batch.existing:
                continue
            if folder.day and folder.day > datetime.now(LONDON).date():
                break
            if key.startswith("live:"):
                events = await scoutworks.events_for(event_year, request)
                if any(key == f"live:{event.id}" for event in events):
                    break
            await upload_index.prepare_batch(request, root)
            return folder.id, filename_prefix(folder.day or event_year, folder.title)
        raise HTTPException(
            409, "This album is no longer available. Select 'Change' and choose another event."
        )
    else:
        events = await scoutworks.events_for(event_year, request)
        event = next((event for event in events if event.id == batch.event_id), None)
        if event is None:
            raise HTTPException(404, "That event is no longer available. Choose an event again.")
        if event.startsAt > datetime.now(LONDON):
            raise HTTPException(422, "This event hasn't started yet. You can upload photos once it begins.")
        album = event_destination(event)
        key = f"live:{event.id}"

    await upload_index.prepare_batch(request, root)
    folder = await drive.get_or_create_album(request, album, key)
    return folder, filename_prefix(album.day or album.year, album.title)


@router.post("/album-links")
async def share_album(album: NewAlbum, request: Request):
    uploads.require(request)
    await uploads.check_membership(request)
    row = await upload_index.query(
        request,
        """
        INSERT INTO album_links (root_id, album_json) VALUES (?, ?)
        ON CONFLICT (root_id, album_json) DO UPDATE SET album_json = excluded.album_json RETURNING id
    """,
        binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID"),
        album.model_dump_json(),
    )
    return {"id": row["id"]}


@router.get("/album-links/{link_id}")
async def shared_album(link_id: str, request: Request):
    uploads.require(request)
    root = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    row = await upload_index.query(
        request,
        "SELECT album_json FROM album_links WHERE root_id = ? AND id = ?",
        root,
        link_id,
    )
    if not row:
        raise HTTPException(404, "This album link is unavailable. Ask for a new link.")
    try:
        album = NewAlbum.model_validate_json(row["album_json"])
    except ValidationError:
        raise HTTPException(410, "This album link is no longer valid. Ask for a new link.") from None

    _, key = manual_destination(album)
    folder = await upload_index.query(
        request,
        """
        SELECT folder_id FROM folders JOIN counters USING (root_id, folder_id)
        WHERE root_id = ? AND slot = ?
        """,
        root,
        "album:" + key,
    )
    result = album.model_dump()
    if folder:
        metadata = await drive.cached_folder(request, folder["folder_id"])
        if metadata is not None:
            result["folder_url"] = drive.FOLDER_URL + folder["folder_id"]
            result.pop("end_date", None)
            if end := drive.album_end(metadata.get("appProperties", {}), album.date):
                result["end_date"] = end
    return result


def nearby(day: CalendarDate, start: CalendarDate, end: CalendarDate | None) -> bool:
    return (start - day).days <= 1 and (day - (end or start)).days <= 1


async def event_choices(
    request: Request, years: Sequence[int], *, day: CalendarDate | None = None, year_only: bool = False
):
    uploads.require(request)
    root = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    now = datetime.now(LONDON)
    published = {}
    if not year_only:
        for year in years:
            for event in await scoutworks.events_for(year, request):
                published[f"live:{event.id}"] = event

    choices = {}
    for key, event in published.items():
        if day:
            start = event.startsAt.astimezone(LONDON).date()
            end = event.endsAt.astimezone(LONDON).date() if event.endsAt else None
            if event.startsAt > now or not nearby(day, start, end):
                continue
            choice = event.model_dump()
            choice["year"] = start.year
        else:
            choice = event.model_dump()
        choices[key] = choice

    saved = []
    today = now.date()
    for year in years:
        folders = await drive.event_folders(request, root, year)
        for key, folder in folders.items():
            if key in choices:
                choice = choices[key]
                url = drive.FOLDER_URL + folder.id
                if "folder_url" in choice and choice["folder_url"] != url:
                    raise HTTPException(409, drive.DUPLICATE_FOLDERS)
                choice["folder_url"] = url
                continue
            if key in published:
                continue
            date = folder.day
            if date is None:
                if day is not None:
                    continue
            elif year_only or date > today or (day and not nearby(day, date, folder.end_date)):
                continue
            choice = {
                "existing": folder.id,
                "folder_url": drive.FOLDER_URL + folder.id,
                "title": folder.title,
                "sections": folder.sections,
                "year": year,
                "startsAt": datetime.combine(date, time.min, LONDON) if date else None,
            }
            if folder.end_date:
                choice["endsAt"] = datetime.combine(folder.end_date, time.max, LONDON)
            saved.append(choice)

    return [*choices.values(), *saved]


@router.get("/events")
async def events(request: Request, year: scoutworks.EventYear) -> dict[str, list[Any]]:
    if not uploads.enabled(request):
        return {"events": await scoutworks.events_for(year, request)}
    choices = await event_choices(request, (year,))
    choices.sort(key=lambda item: (item["startsAt"] is not None, item["startsAt"]), reverse=True)
    return {"events": choices}


@router.get("/album-matches")
async def album_matches(
    request: Request, day: CalendarDate | None = None, year: scoutworks.EventYear | None = None
) -> dict[str, list[Any]]:
    if year is not None and day is None:
        return {"matches": await event_choices(request, (year,), year_only=True)}
    today = datetime.now(LONDON).date()
    if not day or year is not None or day.year < group.founding_year or day > today:
        raise HTTPException(422, "Choose a valid start date.")

    first_year = max(group.founding_year, (day - timedelta(days=1)).year)
    last_year = min(today.year, (day + timedelta(days=1)).year)
    matches = await event_choices(request, range(first_year, last_year + 1), day=day)
    matches.sort(key=lambda item: abs((item["startsAt"].astimezone(LONDON).date() - day).days))
    return {"matches": matches}


@router.post("/uploads/batch")
async def create_upload_batch(
    batch: UploadBatch, request: Request, event_year: scoutworks.EventYear | None = None
):
    config, user = uploads.require(request)
    root = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    await uploads.check_membership(request)
    folder, prefix = await resolve_destination(request, batch, event_year, root)
    first = await upload_index.reserve_numbers(request, root, folder, batch.count)
    ticket = await auth.sign_token(
        {
            "sub": user.sub,
            "root": root,
            "folder": folder,
            "prefix": prefix,
            "first": first,
            "count": batch.count,
        },
        config,
        "album",
        uploads.TICKET_SECONDS,
    )
    return {
        "album": ticket,
        "access": await uploads.upload_access(config, ticket, user.sub),
        "folder_url": drive.FOLDER_URL + folder,
    }


@router.post("/uploads/resume")
async def resume_batch(album: Ticket, request: Request):
    config, data = await uploads.read_ticket(request, album, "album")
    await uploads.check_membership(request)
    return {"access": await uploads.upload_access(config, album, data["sub"])}


@router.post("/uploads/start")
async def start_upload(body: StartUpload, request: Request):
    return await uploads.start_file(request, body)


@router.post("/uploads/complete")
async def complete_upload(receipt: Ticket, request: Request):
    return await uploads.complete(request, receipt)
