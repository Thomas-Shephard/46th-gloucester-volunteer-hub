from fastapi import APIRouter, Depends, FastAPI, Request

from . import auth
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


@app.get("/api/config")
async def config(request: Request):
    session = auth.load_session(request)
    request.state.session = session
    return {
        "name": group.name,
        "user": session.user,
        "requires_reauthentication": session.requires_reauthentication,
    }


app.include_router(api)
