from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import AnyHttpUrl, ValidationError

from . import auth, captions, drive, scoutworks, uploads
from .config import binding
from .group import group, volunteer_links

app = FastAPI(openapi_url=None)
public = APIRouter(prefix="/api")
protected = APIRouter(prefix="/api", dependencies=[Depends(auth.require_user)])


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
    return drive.FOLDER_URL + archive_id if archive_id else None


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
    uploads_enabled = drive.enabled(request)
    return {
        "name": group.name,
        "uploads_enabled": uploads_enabled,
        "captions_enabled": uploads_enabled and all(captions.settings(request)),
        "user": session.user,
        "requires_reauthentication": session.requires_reauthentication,
        "album_sections": [*group.album_sections, "Whole Group"],
        "founding_year": group.founding_year,
        "max_files": uploads.MAX_FILES,
        "max_file_bytes": uploads.MAX_FILE_BYTES,
        "extensions": sorted(drive.MIMES),
    }


@protected.get("/events")
async def events(request: Request, year: scoutworks.EventYear):
    return {"events": await scoutworks.events_for(year, request)}


protected.include_router(uploads.router)
app.include_router(auth.router)
app.include_router(public)
app.include_router(protected)
