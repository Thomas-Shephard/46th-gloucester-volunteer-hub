import time
from datetime import datetime
from typing import Annotated, NamedTuple
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, ValidationError, field_serializer

from . import http
from .config import binding
from .group import group

LONDON = ZoneInfo("Europe/London")
MAX_PAGES = 20
CACHE_SECONDS = 300
CACHE_SIZE = 4
LOAD_ERROR = "Scoutworks events couldn't load. Please try again later."
ACCESS_ERROR = "Scoutworks events are unavailable. Please contact a group admin."


def validate_event_year(year: int) -> int:
    current_year = datetime.now(LONDON).year
    if not group.founding_year <= year <= current_year:
        raise ValueError(f"Choose a year between {group.founding_year} and {current_year}.")
    return year


EventYear = Annotated[int, AfterValidator(validate_event_year)]


class Section(BaseModel):
    name: str = Field(min_length=1, max_length=300)


class Event(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=500)
    startsAt: AwareDatetime
    endsAt: AwareDatetime | None
    sections: list[Section]

    @field_serializer("sections")
    def section_names(self, sections: list[Section]) -> list[str]:
        return [section.name for section in sections]


class EventPage(BaseModel):
    data: list[Event]
    nextCursor: str | None = Field(min_length=1)


async def fetch_page(params: dict[str, str], key: str) -> EventPage:
    url = "https://api.scoutworks.app/api/v1/events?" + urlencode(params)
    try:
        response = await http.request(url, headers={"Authorization": f"Bearer {key}"})
        if response.status == 200:
            return EventPage.model_validate_json(response.body)
    except (OSError, ValidationError):
        raise HTTPException(502, LOAD_ERROR) from None

    if response.status == 429:
        raise HTTPException(503, "Scoutworks is busy. Please try again later.", headers={"Retry-After": "60"})
    if response.status in (401, 403):
        raise HTTPException(503, ACCESS_ERROR)
    raise HTTPException(502, LOAD_ERROR)


async def fetch_events(year: int, key: str) -> list[Event]:
    params = {
        "limit": "200",
        "from": datetime(year, 1, 1, tzinfo=LONDON).isoformat(),
        "to": datetime(year + 1, 1, 1, tzinfo=LONDON).isoformat(),
    }
    events: dict[str, Event] = {}
    cursors: set[str] = set()
    for _ in range(MAX_PAGES):
        page = await fetch_page(params, key)
        for event in page.data:
            events[event.id] = event
        if page.nextCursor is None:
            return sorted(events.values(), key=lambda event: event.startsAt, reverse=True)
        if page.nextCursor in cursors:
            break
        cursors.add(page.nextCursor)
        params["cursor"] = page.nextCursor
    raise HTTPException(502, LOAD_ERROR)


class CachedEvents(NamedTuple):
    expires_at: float
    events: list[Event]


_events_cache: dict[int, CachedEvents] = {}


async def events_for(year: int, request: Request) -> list[Event]:
    key = binding(request, "SCOUTWORKS_API_KEY")
    if not key:
        raise HTTPException(503, ACCESS_ERROR)

    cached = _events_cache.get(year)
    if cached and cached.expires_at > time.monotonic():
        return cached.events

    events = await fetch_events(year, key)
    _events_cache[year] = CachedEvents(time.monotonic() + CACHE_SECONDS, events)
    if len(_events_cache) > CACHE_SIZE:
        oldest = min(_events_cache, key=lambda entry: _events_cache[entry].expires_at)
        del _events_cache[oldest]
    return events
