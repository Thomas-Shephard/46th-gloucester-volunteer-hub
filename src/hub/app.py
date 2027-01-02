from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import AnyHttpUrl, ValidationError

from . import auth
from .config import binding
from .group import group, volunteer_links
from .photos import drive, routes, uploads

app = FastAPI(openapi_url=None)
public = APIRouter(prefix="/api")
protected = APIRouter(prefix="/api", dependencies=[Depends(auth.require_user)])


@app.middleware("http")
async def response_headers(request: Request, call_next):
    request.state.session = None
    response = await call_next(request)
    session: auth.Session | None = request.state.session
    if response.status_code < 400 and session and session.renewal_claims:
        await auth.set_signed_cookie(response, session.config, "session", session.renewal_claims)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "form-action 'self'; frame-ancestors 'none'"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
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
    session = await auth.load_session(request)
    request.state.session = session
    return {
        "name": group.name,
        "uploads_enabled": uploads.enabled(request),
        "user": session.user,
        "requires_reauthentication": session.requires_reauthentication,
        "album_sections": [*group.album_sections, "Whole Group"],
        "founding_year": group.founding_year,
        "max_files": routes.MAX_FILES,
        "max_file_bytes": routes.MAX_FILE_BYTES,
        "extensions": sorted(uploads.INPUT_EXTENSIONS),
    }


protected.include_router(routes.router)
app.include_router(auth.router)
app.include_router(public)
app.include_router(protected)
