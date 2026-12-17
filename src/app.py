import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

if __package__:
    from . import auth, group
else:
    import auth
    import group

app = FastAPI(openapi_url=None)
app.include_router(auth.router)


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
    }
