import hashlib
import secrets
import time
from typing import Any, Literal
from urllib.parse import urlencode

import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from jwt.utils import base64url_encode
from pydantic import BaseModel, Field, ValidationError

from . import google
from .config import AuthSettings, settings
from .group import group

router = APIRouter(prefix="/api/auth")

FLOW_AGE = 600
SESSION_AGE = 90 * 86400
CHECK_INTERVAL = 86400
RENEWAL_INTERVAL = 3600


def sign_token(data: dict[str, Any], config: AuthSettings, purpose: str, lifetime: int) -> str:
    claims = {**data, "kind": purpose, "exp": int(time.time()) + lifetime}
    if purpose == "session":
        claims["iss"] = group.session_issuer
    return jwt.encode(claims, config.session_secret, algorithm="HS256")


def verify_token(token: str | None, config: AuthSettings, purpose: str) -> dict[str, Any] | None:
    if not token:
        return None
    required = ["exp"]
    if purpose == "flow":
        required.extend(("state", "nonce", "verifier"))
    elif purpose == "session":
        required.extend(("sub", "email", "given_name", "internal", "checked"))
    try:
        claims = jwt.decode(
            token,
            config.session_secret,
            algorithms=["HS256"],
            issuer=group.session_issuer if purpose == "session" else None,
            options={"require": required},
        )
    except jwt.PyJWTError:
        return None
    return claims if claims.get("kind") == purpose else None


def cookie_name(config: AuthSettings, purpose: str) -> str:
    prefix = "__Host-" if config.secure_cookies else ""
    return f"{prefix}hub_{purpose}"


def delete_cookie(response: Response, config: AuthSettings, purpose: str) -> None:
    response.delete_cookie(cookie_name(config, purpose), secure=config.secure_cookies, httponly=True)


def set_signed_cookie(
    response: Response, config: AuthSettings, purpose: Literal["session", "flow"], claims: dict[str, Any]
) -> None:
    age = SESSION_AGE if purpose == "session" else FLOW_AGE
    response.set_cookie(
        cookie_name(config, purpose),
        sign_token(claims, config, purpose, age),
        max_age=age,
        httponly=True,
        secure=config.secure_cookies,
    )


def read_signed_cookie(request: Request, config: AuthSettings, purpose: str) -> dict[str, Any] | None:
    cookie = request.cookies.get(cookie_name(config, purpose))
    return verify_token(cookie, config, purpose)


class User(BaseModel, frozen=True, strict=True):
    sub: str
    given_name: str
    email: str = Field(repr=False, exclude=True)
    internal: bool = Field(repr=False, exclude=True)


class Session(BaseModel, frozen=True):
    config: AuthSettings = Field(repr=False, exclude=True)
    user: User | None = None
    requires_reauthentication: bool = False
    renewal_claims: dict[str, Any] | None = Field(default=None, repr=False, exclude=True)


def load_session(request: Request) -> Session:
    config = settings(request)
    claims = read_signed_cookie(request, config, "session")
    if not claims:
        return Session(config=config)

    now = int(time.time())
    if claims["checked"] + CHECK_INTERVAL <= now:
        return Session(config=config, requires_reauthentication=True)

    try:
        user = User.model_validate(claims)
    except ValidationError:
        return Session(config=config)

    issued_at = claims["exp"] - SESSION_AGE
    return Session(
        config=config,
        user=user,
        renewal_claims=claims if now - issued_at >= RENEWAL_INTERVAL else None,
    )


async def require_user(request: Request) -> None:
    session = load_session(request)
    if session.user is None:
        raise HTTPException(401, "Sign in to continue.")

    if request.method not in ("GET", "HEAD", "OPTIONS"):
        check_origin(request, session.config)

    request.state.session = session


def check_origin(request: Request, config: AuthSettings) -> None:
    if request.headers.get("origin") != config.app_origin:
        raise HTTPException(403, "Invalid request origin.")


@router.get("/login")
async def login(
    request: Request,
    renew: bool = False,
    photos: bool = False,
    album: str = "",
    event: str = "",
    year: str = "",
) -> RedirectResponse:
    config = settings(request)
    previous = read_signed_cookie(request, config, "session") if renew else None
    if renew and not previous:
        return RedirectResponse("/", status_code=303)

    flow = {
        "state": secrets.token_urlsafe(32),
        "nonce": secrets.token_urlsafe(32),
        "verifier": secrets.token_urlsafe(32),
    }
    challenge = hashlib.sha256(flow["verifier"].encode()).digest()
    params = {
        "client_id": config.google_client_id,
        "redirect_uri": config.callback_url,
        "response_type": "code",
        "scope": "openid email profile",
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": base64url_encode(challenge).decode("ascii"),
        "code_challenge_method": "S256",
    }
    if photos:
        target = "/photos/"
        if len(album) == 32 and all(c in "0123456789abcdef" for c in album):
            target += "?album=" + album
        elif 0 < len(event) <= 100 and len(year) == 4 and year.isdecimal():
            target += "?" + urlencode({"event": event, "year": year})
        flow["target"] = target
    if previous:
        flow["sub"] = previous["sub"]
        params.update(prompt="none", login_hint=previous["sub"])

    response = RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params), status_code=303
    )
    set_signed_cookie(response, config, "flow", flow)
    return response


def finish_login(config: AuthSettings, target: str, *, sign_out: bool = False) -> RedirectResponse:
    response = RedirectResponse(target, status_code=303)
    delete_cookie(response, config, "flow")
    if sign_out:
        delete_cookie(response, config, "session")
    return response


@router.get("/callback")
async def callback(request: Request, state: str = "", code: str = "", error: str = "") -> RedirectResponse:
    config = settings(request)
    flow = read_signed_cookie(request, config, "flow")
    if not flow or not secrets.compare_digest(flow["state"].encode(), state.encode()):
        return RedirectResponse("/?signin=failed", status_code=303)

    renewal_sub = flow.get("sub")
    renewing = renewal_sub is not None
    if renewing:
        previous = read_signed_cookie(request, config, "session")
        if not previous or previous["sub"] != renewal_sub:
            return finish_login(config, "/")

    failure = "/" if renewing or error == "access_denied" else "/?signin=failed"
    if error or not code or len(code) > 4096:
        return finish_login(config, failure, sign_out=renewing)

    try:
        tokens = await google.request_json(
            google.TOKEN_URL,
            {
                "code": code,
                "client_id": config.google_client_id,
                "client_secret": config.google_client_secret,
                "redirect_uri": config.callback_url,
                "grant_type": "authorization_code",
                "code_verifier": flow["verifier"],
            },
        )
        claims = await google.verify_id_token(
            tokens.get("id_token", ""), flow["nonce"], config.google_client_id
        )
        if renewing and claims["sub"] != renewal_sub:
            return finish_login(config, "/", sign_out=True)

        internal = claims.get("hd") == group.domain
        if not internal and not await google.volunteer_member(request, claims["sub"]):
            return finish_login(config, "/?signin=denied", sign_out=True)
    except HTTPException:
        return finish_login(config, failure, sign_out=renewing)

    name = claims.get("given_name")
    session = {
        "sub": claims["sub"],
        "email": claims["email"],
        "given_name": name.strip()[:100] if isinstance(name, str) else "",
        "internal": internal,
        "checked": int(time.time()),
    }
    response = finish_login(config, flow.get("target", "/"))
    set_signed_cookie(response, config, "session", session)
    return response


@router.post("/logout")
async def logout(request: Request) -> Response:
    config = settings(request)
    check_origin(request, config)
    response = JSONResponse({"signed_out": True})
    delete_cookie(response, config, "flow")
    delete_cookie(response, config, "session")
    return response
