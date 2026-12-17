import re

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import auth
from .config import binding
from .group import group

app = FastAPI(openapi_url=None)
app.include_router(auth.router)
api = APIRouter(prefix="/api", dependencies=[Depends(auth.require_user)])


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
    }


app.include_router(api)
