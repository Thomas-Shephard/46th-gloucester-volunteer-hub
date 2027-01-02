import atexit
import json
import subprocess
import time
from functools import cache
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from src.hub import auth, tokens
from src.hub.app import app
from src.hub.config import LOCAL, AuthSettings
from src.hub.group import group

ENV = {
    "GOOGLE_CLIENT_ID": "test-client",
    "GOOGLE_CLIENT_SECRET": "test-secret",
    "SESSION_SECRET": "test-session-secret-" * 3,
    "APP_ORIGIN": LOCAL,
}
CONFIG = AuthSettings.model_validate(ENV)
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True) | {"kid": "test-key"}


@cache
def token_process():
    # Reuse one Node process for the Worker module across Python requests.
    process = subprocess.Popen(
        ["node", "tests/tokens.js"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    atexit.register(process.communicate)
    return process


async def call_token(operation, *args):
    process = token_process()
    assert process.stdin and process.stdout
    print(json.dumps([operation, *args]), file=process.stdin, flush=True)
    result = json.loads(process.stdout.readline())
    if "error" in result:
        raise tokens.TokenError(result["error"])
    return result["value"]


def hub_client(env, *, headers=None):
    async def worker(scope, receive, send):
        scope["env"] = env
        with patch.object(tokens, "call", call_token):
            await app(scope, receive, send)

    return TestClient(worker, base_url=LOCAL, headers=headers)


def sign_in(client, sub="leader", age=0, lifetime=auth.SESSION_AGE, internal=True, email=None):
    value = jwt.encode(
        {
            "kind": "session",
            "iss": group.session_issuer,
            "exp": int(time.time()) + lifetime,
            "sub": sub,
            "email": email or "leader@" + group.domain,
            "given_name": "",
            "internal": internal,
            "checked": int(time.time()) - age,
        },
        CONFIG.session_secret,
        algorithm="HS256",
    )
    client.cookies.set("hub_session", value, domain="localhost.local", path="/")


def create_id_token(login_nonce, **changes):
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CONFIG.google_client_id,
        "sub": "user-1",
        "exp": now + 300,
        "iat": now,
        "hd": group.domain,
        "email": "leader@" + group.domain,
        "email_verified": True,
        "nonce": login_nonce,
        **changes,
    }
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": JWK["kid"]})
