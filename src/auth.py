"""Google sign-in; no Drive credentials or Google access tokens reach the browser."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import quote, urlencode

import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

if __package__:
    from .group import DOMAIN, PRODUCTION, VOLUNTEERS
else:
    from group import DOMAIN, PRODUCTION, VOLUNTEERS

SESSION_AGE = 90 * 86400
CHECK_INTERVAL = 86400
router = APIRouter(prefix="/api/auth")
LOCAL = "http://localhost:8787"
# Google and the runtime can disagree slightly about when a token was issued.
GOOGLE_CLOCK_SKEW_SECONDS = 60
_keys = (0, [])
_tokens = {}
MEMBER_SCOPE = "https://www.googleapis.com/auth/admin.directory.group.member.readonly"


def binding(request, name):
    env = request.scope.get("env")
    return getattr(env, name, "") if env is not None else os.environ.get(name, "")


def settings(request):
    result = {
        name: binding(request, name)
        for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "SESSION_SECRET", "APP_ORIGIN")
    }
    if not any(result.values()):
        return None
    if (
        not all(result.values())
        or len(result["SESSION_SECRET"]) < 32
        or result["APP_ORIGIN"] not in (LOCAL, PRODUCTION)
    ):
        raise HTTPException(503, "Sign-in configuration is incomplete.")
    return result


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def seal(data, config, kind, lifetime):
    claims = {**data, "kind": kind, "exp": int(time.time()) + lifetime}
    if kind == "volunteer":
        claims["iss"] = f"{DOMAIN}/{VOLUNTEERS}"
    return jwt.encode(claims, config["SESSION_SECRET"], algorithm="HS256")


def unseal(value, config, kind):
    try:
        data = jwt.decode(
            value, config["SESSION_SECRET"], algorithms=["HS256"], options={"require": ["exp", "kind"]}
        )
        if kind == "volunteer" and data.get("iss") != f"{DOMAIN}/{VOLUNTEERS}":
            return None
        return data if data["kind"] == kind else None
    except jwt.PyJWTError:
        return None


def cookie_name(config, kind):
    return ("__Host-" if config["APP_ORIGIN"] == PRODUCTION else "") + "photo_" + kind


def set_cookie(response, config, kind, value, age):
    response.set_cookie(
        cookie_name(config, kind),
        value,
        max_age=age,
        httponly=True,
        secure=config["APP_ORIGIN"] == PRODUCTION,
        samesite="lax",
        path="/",
    )


def session_for(request, config):
    return unseal(request.cookies.get(cookie_name(config, "session"), ""), config, "volunteer")


def load_session(request, config):
    session = session_for(request, config)
    if not session:
        return
    now = int(time.time())
    if "internal" not in session or session["checked"] + CHECK_INTERVAL <= now:
        request.state.recheck = True
        return
    request.state.user = {k: session[k] for k in ("sub", "email", "given_name")}
    request.state.internal = session["internal"]
    if request.url.path == "/api/config" or session["exp"] <= now + SESSION_AGE - 3600:
        request.state.renew = seal(session, config, "volunteer", SESSION_AGE)


def check_origin(request, config):
    if request.headers.get("origin") != config["APP_ORIGIN"]:
        raise HTTPException(403, "Reload the app and try again.")


async def google_json(request, url, form=None, *, bearer=None):
    headers = {"Authorization": "Bearer " + bearer} if bearer else {}
    try:
        if "env" in request.scope:
            from js import AbortSignal, fetch
            from pyodide.ffi import to_js

            options = {"method": "POST" if form else "GET", "signal": AbortSignal.timeout(15000)}
            if bearer:
                options["headers"] = headers
            if form:
                options.update(
                    body=urlencode(form), headers={"Content-Type": "application/x-www-form-urlencoded"}
                )
            response = await fetch(
                url, **{k: to_js(v) if isinstance(v, dict) else v for k, v in options.items()}
            )
            status, body = response.status, await response.text()
        else:
            import httpx

            async with httpx.AsyncClient(timeout=15) as client:
                response = (
                    await client.post(url, data=form) if form else await client.get(url, headers=headers)
                )
            status, body = response.status_code, response.text
        if bearer and status == 404:
            return None
        if status != 200:
            raise ValueError("Upstream rejected request")
        return json.loads(body)
    except Exception as exc:
        # Never include upstream tokens, secrets or response bodies in errors.
        raise HTTPException(502, "Google sign-in is unavailable. Please try signing in again.") from exc


async def access_token(request, scope):
    expires, token = _tokens.get(scope, (0, None))
    if expires > time.monotonic():
        return token
    raw = binding(request, "DRIVE_CREDENTIALS")
    if not raw:
        raise HTTPException(503, "Google service account unavailable.")
    key = json.loads(raw)
    if not key.get("client_email") or key["client_email"] != binding(request, "DRIVE_SERVICE_ACCOUNT"):
        raise HTTPException(503, "Unexpected Google service account configuration.")
    now = int(time.time())
    claims = {
        "iss": key["client_email"],
        "scope": scope,
        "aud": "https://oauth2.googleapis.com/token",
        "iat": now,
        "exp": now + 600,
    }
    if "env" in request.scope:
        from js import Object, crypto
        from pyodide.ffi import to_js

        der = base64.b64decode(
            "".join(line for line in key["private_key"].splitlines() if not line.startswith("---"))
        )
        algorithm = to_js({"name": "RSASSA-PKCS1-v1_5", "hash": "SHA-256"}, dict_converter=Object.fromEntries)
        private = await crypto.subtle.importKey("pkcs8", to_js(der), algorithm, False, to_js(["sign"]))
        message = (
            b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()) + "." + b64(json.dumps(claims).encode())
        )
        signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", private, to_js(message.encode()))
        assertion = message + "." + b64(signature.to_py())
    else:
        assertion = jwt.encode(claims, key["private_key"], algorithm="RS256")
    result = await google_json(
        request,
        "https://oauth2.googleapis.com/token",
        {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
    )
    _tokens[scope] = (time.monotonic() + min(int(result["expires_in"]), 3600) - 60, result["access_token"])
    return result["access_token"]


async def volunteer_member(request, subject):
    token = await access_token(request, MEMBER_SCOPE)
    url = f"https://admin.googleapis.com/admin/directory/v1/groups/{quote(VOLUNTEERS, safe='@')}/members/{quote(subject, safe='')}"
    member = await google_json(request, url, bearer=token)
    return bool(
        member
        and member.get("type") == "USER"
        and member.get("id") == subject
        and member.get("status") == "ACTIVE"
    )


async def verify_id_token(token, nonce, config, request):
    global _keys
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError("Invalid signing algorithm")
        if _keys[0] < time.monotonic():
            data = await google_json(request, "https://www.googleapis.com/oauth2/v3/certs")
            _keys = (time.monotonic() + 300, data["keys"])
        key = next(k for k in _keys[1] if k["kid"] == header["kid"] and k.get("kty") == "RSA")
        if "env" in request.scope:
            from js import Object, crypto
            from pyodide.ffi import to_js

            algorithm = to_js(
                {"name": "RSASSA-PKCS1-v1_5", "hash": "SHA-256"}, dict_converter=Object.fromEntries
            )
            public_key = await crypto.subtle.importKey(
                "jwk", to_js(key, dict_converter=Object.fromEntries), algorithm, False, to_js(["verify"])
            )
            message, signature = token.rsplit(".", 1)
            valid = await crypto.subtle.verify(
                "RSASSA-PKCS1-v1_5",
                public_key,
                to_js(base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))),
                to_js(message.encode()),
            )
            if not valid:
                raise ValueError("Invalid signature")
            claims = jwt.decode(
                token,
                options={
                    "verify_signature": False,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_nbf": True,
                    "verify_aud": True,
                    "verify_iss": True,
                    "require": ["exp", "iat", "sub", "iss", "aud"],
                },
                audience=config["GOOGLE_CLIENT_ID"],
                issuer=["https://accounts.google.com", "accounts.google.com"],
                leeway=GOOGLE_CLOCK_SKEW_SECONDS,
            )
        else:
            claims = jwt.decode(
                token,
                jwt.algorithms.RSAAlgorithm.from_jwk(key),
                algorithms=["RS256"],
                audience=config["GOOGLE_CLIENT_ID"],
                issuer=["https://accounts.google.com", "accounts.google.com"],
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
                leeway=GOOGLE_CLOCK_SKEW_SECONDS,
            )
        if claims.get("email_verified") is not True:
            raise HTTPException(403, "Please use a verified Google account.")
        if (
            not isinstance(claims.get("email"), str)
            or not claims.get("sub")
            or claims.get("nonce") != nonce
            or claims.get("azp", config["GOOGLE_CLIENT_ID"]) != config["GOOGLE_CLIENT_ID"]
        ):
            raise ValueError("Invalid account or nonce")
        return claims
    except HTTPException:
        raise
    except Exception as exc:
        # Exception class only: never log token contents, callback codes or user claims.
        print("Google ID-token validation failed:", type(exc).__name__)
        raise HTTPException(
            403, "Google sign-in could not be verified. Start a fresh sign-in from the home page."
        ) from exc


@router.get("/login")
async def login(request: Request, renew: bool = False, photos: bool = False):
    config = settings(request)
    if not config:
        raise HTTPException(503, "Google sign-in has not been configured.")
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    params = {
        "client_id": config["GOOGLE_CLIENT_ID"],
        "redirect_uri": config["APP_ORIGIN"] + "/api/auth/callback",
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": b64(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
    }
    flow = {"state": state, "nonce": nonce, "verifier": verifier, "photos": photos}
    event = request.query_params.get("event", "")
    year = request.query_params.get("year", "")
    album = request.query_params.get("album", "")
    if photos and len(album) == 32 and all(c in "0123456789abcdef" for c in album):
        flow["album"] = album
    elif photos and 0 < len(event) <= 100 and len(year) == 4 and year.isdecimal():
        flow["event"] = event
        flow["year"] = year
    if renew:
        previous = session_for(request, config)
        if not previous:
            return RedirectResponse("/", status_code=303)
        flow["sub"] = previous["sub"]
        params.update(prompt="none", login_hint=previous["sub"])
    response = RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params), status_code=303
    )
    set_cookie(response, config, "flow", seal(flow, config, "flow", 600), 600)
    return response


@router.get("/callback")
async def callback(request: Request):
    config = settings(request)
    if not config:
        raise HTTPException(503, "Google sign-in has not been configured.")
    try:
        flow = unseal(request.cookies.get(cookie_name(config, "flow"), ""), config, "flow")
        state = request.query_params.get("state", "")
        if not flow or not hmac.compare_digest(flow["state"], state):
            raise HTTPException(400, "Sign-in expired. Please start again.")
        code = request.query_params.get("code", "")
        error = request.query_params.get("error")
        if error == "access_denied" and "sub" not in flow:
            response = RedirectResponse("/", status_code=303)
            set_cookie(response, config, "flow", "", 0)
            return response
        if error or not code or len(code) > 4096:
            raise HTTPException(400, "Google sign-in failed. Please try again.")
        tokens = await google_json(
            request,
            "https://oauth2.googleapis.com/token",
            {
                "code": code,
                "client_id": config["GOOGLE_CLIENT_ID"],
                "client_secret": config["GOOGLE_CLIENT_SECRET"],
                "redirect_uri": config["APP_ORIGIN"] + "/api/auth/callback",
                "grant_type": "authorization_code",
                "code_verifier": flow["verifier"],
            },
        )
        claims = await verify_id_token(tokens.get("id_token", ""), flow["nonce"], config, request)
        name = claims.get("given_name")
        name = name.strip()[:100] if isinstance(name, str) else ""
        if "sub" in flow:
            previous = session_for(request, config)
            if not previous or previous["sub"] != flow["sub"] or claims["sub"] != flow["sub"]:
                raise HTTPException(403, "Session changed.")
        internal = claims.get("hd") == DOMAIN
        if not internal and not await volunteer_member(request, claims["sub"]):
            response = RedirectResponse("/?signin=denied", status_code=303)
            set_cookie(response, config, "session", "", 0)
            set_cookie(response, config, "flow", "", 0)
            return response
        value = seal(
            {
                "sub": claims["sub"],
                "email": claims["email"],
                "given_name": name,
                "internal": internal,
                "checked": int(time.time()),
            },
            config,
            "volunteer",
            SESSION_AGE,
        )
        target = "/photos/" if flow.get("photos") else "/"
        if "album" in flow:
            target += "?album=" + flow["album"]
        elif "event" in flow:
            target += "?" + urlencode({"event": flow["event"], "year": flow["year"]})
        response = RedirectResponse(target, status_code=303)
        set_cookie(response, config, "session", value, SESSION_AGE)
    except HTTPException as exc:
        if flow and "sub" in flow and hmac.compare_digest(flow["state"], state):
            response = RedirectResponse("/", status_code=303)
            set_cookie(response, config, "session", "", 0)
        elif "text/html" in request.headers.get("accept", ""):
            response = RedirectResponse("/?signin=failed", status_code=303)
        else:
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    set_cookie(response, config, "flow", "", 0)
    return response


@router.post("/logout")
async def logout(request: Request):
    config = settings(request)
    if not config:
        raise HTTPException(503, "Sign-in is not configured.")
    check_origin(request, config)
    response = JSONResponse({"signed_out": True})
    set_cookie(response, config, "flow", "", 0)
    set_cookie(response, config, "session", "", 0)
    return response
