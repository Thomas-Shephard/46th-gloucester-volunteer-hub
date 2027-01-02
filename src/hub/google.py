import json
import time
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import HTTPException, Request

from . import http, tokens
from .config import binding
from .group import group

TOKEN_URL = "https://oauth2.googleapis.com/token"
MEMBER_SCOPE = "https://www.googleapis.com/auth/admin.directory.group.member.readonly"

_keys: tuple[float, dict[str, Any]] | None = None
_tokens: dict[tuple[str, str], tuple[float, str]] = {}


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
    raise HTTPException(502, "The request to Google failed.")


async def access_token(request: Request, scope: str) -> str:
    email = binding(request, "GOOGLE_SERVICE_ACCOUNT_EMAIL")
    cache_key = (email, scope)
    cached = _tokens.get(cache_key)
    if cached and cached[0] > time.monotonic():
        return cached[1]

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
        assertion = await tokens.call("assertion", claims, private_key)
    except tokens.TokenError:
        raise HTTPException(503, "Google service account key unavailable.") from None

    result = await request_json(
        TOKEN_URL,
        {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
    )
    token = result.get("access_token")
    lifetime = result.get("expires_in")
    if not isinstance(token, str) or not token.strip() or type(lifetime) is not int or lifetime <= 0:
        raise HTTPException(502, "Invalid Google access token response.")
    _tokens[cache_key] = (time.monotonic() + min(lifetime, 3600) - 60, token)
    return token


async def volunteer_member(request: Request, subject: str) -> bool:
    token = await access_token(request, MEMBER_SCOPE)
    address = quote(group.volunteers_group, safe="@")
    member_id = quote(subject, safe="")
    url = f"https://admin.googleapis.com/admin/directory/v1/groups/{address}/members/{member_id}"
    member = await request_json(url, bearer=token, allow_missing=True)
    return member.get("type") == "USER" and member.get("id") == subject and member.get("status") == "ACTIVE"


async def verify_id_token(token: str, nonce: str, client_id: str) -> dict[str, Any]:
    global _keys
    try:
        claims = None
        if _keys and _keys[0] > time.monotonic():
            claims = await tokens.call("identity", token, _keys[1], client_id)
        if not claims:
            keys = await request_json("https://www.googleapis.com/oauth2/v3/certs")
            claims = await tokens.call("identity", token, keys, client_id)
            if not claims:
                raise ValueError("Unknown signing key")
            _keys = (time.monotonic() + 300, keys)
        if claims.get("nonce") != nonce or claims.get("azp", client_id) != client_id:
            raise ValueError("Sign-in request mismatch")
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError("Missing Google account ID")

        email = claims.get("email")
        if not isinstance(email, str) or not email.strip() or claims.get("email_verified") is not True:
            raise ValueError("Missing verified email")
        return claims
    except ValueError as exc:
        reason = str(exc) if isinstance(exc, tokens.TokenError) else "Invalid claims"
        print("Google ID-token validation failed:", reason)
        raise HTTPException(403, "Google sign-in could not be verified.") from None
