import json
import time
from typing import Any
from urllib.parse import quote, urlencode

import jwt
from fastapi import HTTPException, Request
from jwt.jwk_set_cache import JWKSetCache

from . import http
from .config import binding
from .group import group

TOKEN_URL = "https://oauth2.googleapis.com/token"
MEMBER_SCOPE = "https://www.googleapis.com/auth/admin.directory.group.member.readonly"
CLOCK_SKEW_SECONDS = 60

_keys = JWKSetCache(lifespan=300)
_tokens: dict[str, tuple[float, str]] = {}


async def request_json(
    url: str,
    form: dict[str, str] | None = None,
    *,
    bearer: str | None = None,
    allow_missing: bool = False,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    try:
        if form is None:
            response = await http.request(url, headers=headers)
        else:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            response = await http.request(url, headers=headers, method="POST", body=urlencode(form))
        if response.status == 404 and allow_missing:
            return {}
        if response.status == 200:
            data = json.loads(response.body)
            if isinstance(data, dict):
                return data
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        pass
    raise HTTPException(502, "Google sign-in is unavailable. Please try signing in again.")


async def access_token(request: Request, scope: str) -> str:
    cached = _tokens.get(scope)
    if cached and cached[0] > time.monotonic():
        return cached[1]

    email = binding(request, "GOOGLE_SERVICE_ACCOUNT_EMAIL")
    private_key = binding(request, "GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY")
    if not email or not private_key:
        raise HTTPException(503, "Google service account unavailable.")

    now = int(time.time())
    claims = {
        "iss": email,
        "scope": scope,
        "aud": TOKEN_URL,
        "iat": now,
        "exp": now + 600,
    }
    try:
        assertion = jwt.encode(claims, private_key, algorithm="RS256")
    except (jwt.InvalidKeyError, TypeError, ValueError):
        raise HTTPException(503, "Google service account key unavailable.") from None

    result = await request_json(
        TOKEN_URL,
        {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
    )
    token = result.get("access_token")
    lifetime = result.get("expires_in")
    if not isinstance(token, str) or not token.strip() or type(lifetime) is not int or lifetime <= 0:
        raise HTTPException(502, "Invalid Google access token response.")
    _tokens[scope] = (time.monotonic() + min(lifetime, 3600) - 60, token)
    return token


async def volunteer_member(request: Request, subject: str) -> bool:
    token = await access_token(request, MEMBER_SCOPE)
    address = quote(group.volunteers_group, safe="@")
    member_id = quote(subject, safe="")
    url = f"https://admin.googleapis.com/admin/directory/v1/groups/{address}/members/{member_id}"
    member = await request_json(url, bearer=token, allow_missing=True)
    return member.get("type") == "USER" and member.get("id") == subject and member.get("status") == "ACTIVE"


async def signing_key(kid: str) -> jwt.PyJWK:
    keys = _keys.get()
    if keys is None or not any(key.key_id == kid for key in keys):
        data = await request_json("https://www.googleapis.com/oauth2/v3/certs")
        keys = jwt.PyJWKSet.from_dict(data)
        _keys.put(keys)
    return keys[kid]


async def verify_id_token(token: str, nonce: str, client_id: str) -> dict[str, Any]:
    try:
        kid = jwt.get_unverified_header(token)["kid"]
        key = await signing_key(kid)
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            audience=client_id,
            issuer=["https://accounts.google.com", "accounts.google.com"],
            leeway=CLOCK_SKEW_SECONDS,
        )
        if claims.get("nonce") != nonce or claims.get("azp", client_id) != client_id:
            raise jwt.InvalidTokenError("Sign-in request mismatch")
        if not claims["sub"]:
            raise jwt.InvalidTokenError("Missing Google account ID")

        email = claims.get("email")
        if not isinstance(email, str) or not email.strip() or claims.get("email_verified") is not True:
            raise jwt.InvalidTokenError("Missing verified email")
        return claims
    except (jwt.PyJWTError, KeyError, ValueError, TypeError) as exc:
        print("Google ID-token validation failed:", type(exc).__name__)
        raise HTTPException(403, "Google sign-in could not be verified.") from exc
