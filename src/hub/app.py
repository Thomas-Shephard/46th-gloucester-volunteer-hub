from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import AfterValidator, AnyHttpUrl, ValidationError

from . import auth, scoutworks
from .config import binding
from .group import group, volunteer_links
from .scoutworks import LONDON

app = FastAPI(openapi_url=None)
public = APIRouter(prefix="/api")
protected = APIRouter(prefix="/api", dependencies=[Depends(auth.require_user)])


def validate_event_year(year: int) -> int:
    current_year = datetime.now(LONDON).year
    if not group.founding_year <= year <= current_year:
        raise ValueError(f"Choose a year between {group.founding_year} and {current_year}.")
    return year


EventYear = Annotated[int, AfterValidator(validate_event_year)]


@app.middleware("http")
async def response_headers(request: Request, call_next):
    request.state.session = None
    response = await call_next(request)
    session: auth.Session | None = request.state.session
    if response.status_code < 400 and session and session.renewal_claims:
        auth.set_signed_cookie(response, session.config, "session", session.renewal_claims)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


def archive_url(archive_id: str) -> str | None:
    return "https://drive.google.com/drive/folders/" + archive_id if archive_id else None


def form_url(value: str) -> str | None:
    if not value.lower().startswith("https://"):
        return None
    try:
        url = AnyHttpUrl(value)
    except ValidationError:
        return None
    return None if url.username or url.password else str(url)


@protected.get("/links")
async def hub_links(request: Request):
    return volunteer_links(
        archive_url=archive_url(binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")),
        incident_form_url=form_url(binding(request, "GROUP_INCIDENT_FORM_URL")),
        activity_form_url=form_url(binding(request, "ACTIVITY_NOTIFICATION_FORM_URL")),
    )


@public.get("/config")
async def config(request: Request):
    session = auth.load_session(request)
    request.state.session = session
    return {
        "name": group.name,
        "user": session.user,
        "requires_reauthentication": session.requires_reauthentication,
    }


@protected.get("/events")
async def events(request: Request, year: EventYear):
    return {"events": await scoutworks.events_for(year, request)}


app.include_router(auth.router)
app.include_router(public)
app.include_router(protected)
