import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException, Request
from helpers import CONFIG, JWK, KEY, call_token, create_id_token

from src.hub import google, http, tokens
from src.hub.group import group

PRIVATE_KEY = KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


class GoogleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(google._tokens, clear=True))
        self.enterContext(patch.object(google, "_keys", None))
        self.enterContext(patch.object(tokens, "call", call_token))

    async def test_rotated_key_is_fetched_once_and_cached(self):
        google._keys = (time.monotonic() + 300, {"keys": [JWK | {"kid": "old"}]})
        token = create_id_token("nonce")
        with patch.object(google, "request_json", return_value={"keys": [JWK]}) as fetch:
            for _ in range(2):
                claims = await google.verify_id_token(token, "nonce", CONFIG.google_client_id)
                self.assertEqual(claims["sub"], "user-1")
            fetch.assert_awaited_once()

    async def test_unknown_signing_key_is_rejected_after_one_fetch(self):
        with patch.object(google, "request_json", return_value={"keys": [JWK | {"kid": "other"}]}) as fetch:
            with self.assertRaises(HTTPException) as error:
                await google.verify_id_token(create_id_token("nonce"), "nonce", CONFIG.google_client_id)
            self.assertEqual(error.exception.status_code, 403)
            fetch.assert_awaited_once()

    async def test_clock_skew_is_bounded(self):
        google._keys = (time.monotonic() + 300, {"keys": [JWK]})
        now = int(time.time())
        token = create_id_token("nonce", iat=now + 30)
        await google.verify_id_token(token, "nonce", CONFIG.google_client_id)
        for changes in ({"iat": now + 120}, {"nbf": now + 120}, {"exp": now - 120}):
            with self.subTest(changes=changes):
                token = create_id_token("nonce", **changes)
                with self.assertRaises(HTTPException) as error:
                    await google.verify_id_token(token, "nonce", CONFIG.google_client_id)
                self.assertEqual(error.exception.status_code, 403)

    async def test_invalid_service_account_never_sends_an_assertion(self):
        for email, key in [
            ("", PRIVATE_KEY),
            ("service@example.org", ""),
            ("service@example.org", "invalid"),
            ("service@example.org", "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"),
        ]:
            env = SimpleNamespace(GOOGLE_SERVICE_ACCOUNT_EMAIL=email, GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY=key)
            request = Request({"type": "http", "env": env})
            with (
                self.subTest(email=email, has_key=bool(key)),
                patch.object(google, "request_json") as exchange,
            ):
                with self.assertRaises(HTTPException) as error:
                    await google.access_token(request, "directory")
                self.assertEqual(error.exception.status_code, 503)
                exchange.assert_not_awaited()

    async def test_only_valid_tokens_are_cached_by_account_and_scope(self):
        email = "service@example.org"
        env = SimpleNamespace(
            GOOGLE_SERVICE_ACCOUNT_EMAIL=email, GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY=PRIVATE_KEY
        )
        request = Request({"type": "http", "env": env})
        responses = [
            {"access_token": "first", "expires_in": 3600},
            {"access_token": "", "expires_in": 3600},
            {"access_token": "second", "expires_in": 3600},
            {"access_token": "replacement", "expires_in": 3600},
        ]
        with patch.object(google, "request_json", side_effect=responses) as exchange:
            self.assertEqual(await google.access_token(request, "directory"), "first")
            assertion = exchange.await_args_list[0].args[1]["assertion"]
            claims = jwt.decode(assertion, KEY.public_key(), algorithms=["RS256"], audience=google.TOKEN_URL)
            self.assertEqual(claims["iss"], email)
            self.assertEqual(claims["scope"], "directory")
            self.assertEqual(await google.access_token(request, "directory"), "first")
            exchange.assert_awaited_once()

            with self.assertRaises(HTTPException) as error:
                await google.access_token(request, "drive")
            self.assertEqual(error.exception.status_code, 502)
            self.assertEqual(await google.access_token(request, "drive"), "second")

            env.GOOGLE_SERVICE_ACCOUNT_EMAIL = "replacement@example.org"
            self.assertEqual(await google.access_token(request, "drive"), "replacement")

    async def test_upstream_errors_do_not_expose_response_details(self):
        for failure in (
            http.HttpResponse(404, b"private"),
            http.HttpResponse(200, b"private"),
            http.HttpResponse(200, b"\xff"),
            http.HttpResponse(200, b"[]"),
            TimeoutError("private"),
        ):
            with self.subTest(failure=failure), patch.object(http, "request", side_effect=[failure]):
                with self.assertRaises(HTTPException) as error:
                    await google.request_json(google.TOKEN_URL)
                self.assertEqual(error.exception.status_code, 502)
                self.assertEqual(error.exception.detail, "The request to Google failed.")

    async def test_directory_requires_a_matching_active_user(self):
        member = {"type": "USER", "id": "user-1", "status": "ACTIVE"}
        request = Request({"type": "http"})
        with patch.object(google, "access_token", return_value="directory-token") as token:
            with patch.object(google, "request_json", return_value=member) as lookup:
                self.assertTrue(await google.volunteer_member(request, "user-1"))
                token.assert_awaited_once_with(request, google.MEMBER_SCOPE)
                lookup.assert_awaited_once_with(
                    f"https://admin.googleapis.com/admin/directory/v1/groups/{group.volunteers_group}/members/user-1",
                    bearer="directory-token",
                    allow_missing=True,
                )
            for changes in ({"id": "other"}, {"type": "GROUP"}, {"status": "SUSPENDED"}):
                with (
                    self.subTest(changes=changes),
                    patch.object(google, "request_json", return_value=member | changes),
                ):
                    self.assertFalse(await google.volunteer_member(request, "user-1"))

    async def test_directory_404_means_not_a_member(self):
        with (
            patch.object(google, "access_token", return_value="token"),
            patch.object(http, "request", return_value=http.HttpResponse(404, b"")),
        ):
            self.assertFalse(await google.volunteer_member(Request({"type": "http"}), "user-1"))
