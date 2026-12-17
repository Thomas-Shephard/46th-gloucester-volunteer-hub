import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Request
from fastapi.testclient import TestClient

from src.hub import auth, google, http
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


def hub_client(env, *, headers=None):
    async def worker(scope, receive, send):
        scope["env"] = env
        await app(scope, receive, send)

    return TestClient(worker, base_url=LOCAL, headers=headers)


def sign_in(client, sub="leader", age=0, lifetime=auth.SESSION_AGE, internal=True, email=None):
    value = auth.sign_token(
        {
            "sub": sub,
            "email": email or "leader@" + group.domain,
            "given_name": "",
            "internal": internal,
            "checked": int(time.time()) - age,
        },
        CONFIG,
        "session",
        lifetime,
    )
    client.cookies.set("hub_session", value, domain="localhost.local", path="/")


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key())) | {"kid": "test-key"}

    def setUp(self):
        self.enterContext(patch("src.hub.app.events_for", return_value=[]))
        self.env = SimpleNamespace(**ENV)
        self.client = hub_client(self.env)
        google._keys.put({"keys": [self.jwk]})
        self.addCleanup(google._keys.put, None)

    def start(self):
        response = self.client.get("/api/auth/login", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        query = parse_qs(urlsplit(response.headers["location"]).query)
        self.assertEqual(query["redirect_uri"], [LOCAL + "/api/auth/callback"])
        self.assertNotIn("hd", query)
        self.assertEqual(query["scope"], ["openid email profile"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        return query

    def token(self, query, changes=None):
        claims = {
            "iss": "https://accounts.google.com",
            "aud": "test-client",
            "sub": "user-1",
            "exp": int(time.time()) + 300,
            "iat": int(time.time()),
            "hd": group.domain,
            "email": "leader@" + group.domain,
            "email_verified": True,
            "nonce": query["nonce"][0],
        }
        claims.update(changes or {})
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "test-key"})

    def finish(self, query, token):
        with patch("src.hub.google.request_json", AsyncMock(return_value={"id_token": token})):
            return self.client.get(
                "/api/auth/callback",
                params={"code": "test-code", "state": query["state"][0]},
                follow_redirects=False,
            )

    def test_direct_upload_link_returns_to_uploader(self):
        result = self.client.get("/api/auth/login?photos=true", follow_redirects=False)
        query = parse_qs(urlsplit(result.headers["location"]).query)
        self.assertEqual(self.finish(query, self.token(query)).headers["location"], "/photos/")

    def test_shared_album_survives_google_sign_in(self):
        album = "a" * 32
        result = self.client.get(
            "/api/auth/login", params={"photos": "true", "album": album}, follow_redirects=False
        )
        query = parse_qs(urlsplit(result.headers["location"]).query)
        self.assertNotIn("album", query)
        self.assertEqual(self.finish(query, self.token(query)).headers["location"], "/photos/?album=" + album)

    def test_shared_event_survives_google_sign_in_without_arbitrary_redirect(self):
        result = self.client.get(
            "/api/auth/login",
            params={"photos": "true", "year": "2024", "event": "abc&next=//example.org"},
            follow_redirects=False,
        )
        query = parse_qs(urlsplit(result.headers["location"]).query)
        self.assertNotIn("event", query)
        redirect = self.finish(query, self.token(query)).headers["location"]
        self.assertEqual(redirect, "/photos/?event=abc%26next%3D%2F%2Fexample.org&year=2024")

    def test_api_headers_on_signed_out_requests(self):
        for origin in (LOCAL, "https://preview.example.org", group.production_origin):
            with self.subTest(origin=origin):
                response = self.client.get(origin + "/api/events?year=2026")
                self.assertEqual(response.status_code, 401)
                self.assertEqual("strict-transport-security" in response.headers, origin == group.production_origin)
                self.assertEqual(response.headers["x-robots-tag"], "noindex, nofollow")
                self.assertIn("form-action 'self'", response.headers["content-security-policy"])
                self.assertIn("geolocation=()", response.headers["permissions-policy"])

    def test_invalid_sign_in_settings(self):
        for env in (
            {},
            ENV | {"GOOGLE_CLIENT_ID": ""},
            ENV | {"GOOGLE_CLIENT_SECRET": ""},
            ENV | {"SESSION_SECRET": "x" * 31},
            ENV | {"APP_ORIGIN": "https://other.example"},
        ):
            with self.subTest(keys=list(env)):
                response = hub_client(SimpleNamespace(**env)).get("/api/config")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "Sign-in configuration is incomplete."})

    def test_sign_in_gate_session_csrf_and_logout(self):
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
        self.assertIsNone(self.client.get("/api/config").json()["user"])
        query = self.start()
        response = self.finish(query, self.token(query))
        self.assertEqual(response.status_code, 303)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        config = self.client.get("/api/config")
        self.assertEqual(
            config.json()["user"],
            {"sub": "user-1", "given_name": ""},
        )
        self.assertNotIn(CONFIG.google_client_secret, config.text)
        self.assertNotIn(response.cookies["hub_session"], config.text)
        self.assertNotIn("set-cookie", config.headers)
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 200)
        self.assertEqual(
            self.client.post(
                "/api/uploads/batch", headers={"Origin": "https://attacker.example"}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post("/api/auth/logout", headers={"Origin": "https://attacker.example"}).status_code,
            403,
        )
        self.start()
        self.assertEqual(
            self.client.post("/api/auth/logout", headers={"Origin": LOCAL}).status_code, 200
        )
        self.assertNotIn("hub_flow", self.client.cookies)
        self.assertNotIn("hub_session", self.client.cookies)
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)

    def test_group_access_and_links_follow_configuration(self):
        endpoint = "/api/config?hub=true"
        self.assertEqual(self.client.get(endpoint).json()["links"], {})
        sign_in(self.client)
        previous = group.domain
        other = "elsewhere.test" if previous == "example.test" else "example.test"
        with (
            patch.object(group, "domain", other),
            patch.object(group, "volunteers_group", "team@example.test"),
            patch.object(group, "links", {"Example": [("Shop", "https://example.test/", "shop")]}),
        ):
            self.assertIsNone(self.client.get(endpoint).json()["user"])
            query = self.start()
            with patch("src.hub.google.volunteer_member", return_value=False) as member:
                denied = self.finish(
                    query, self.token(query, {"hd": previous, "email": "leader@" + previous})
                )
                self.assertEqual(denied.headers["location"], "/?signin=denied")
                member.assert_awaited_once()
                query = self.start()
                self.finish(query, self.token(query))
                member.assert_awaited_once()
            self.assertEqual(self.client.get(endpoint).json()["links"]["Example"][0][0], "Shop")
            self.assertEqual(self.client.get("/api/config").json()["links"], {})
            with patch.object(group, "volunteers_group", "new-team@example.test"):
                self.assertIsNone(self.client.get(endpoint).json()["user"])

    def test_browser_cancellation_and_failed_sign_in(self):
        for error, target in [("access_denied", "/"), ("server_error", "/?signin=failed")]:
            query = self.start()
            with patch("src.hub.google.request_json", AsyncMock()) as exchange:
                result = self.client.get(
                    "/api/auth/callback",
                    headers={"Accept": "text/html"},
                    params={"state": query["state"][0], "error": error},
                    follow_redirects=False,
                )
                exchange.assert_not_awaited()
            self.assertEqual(result.status_code, 303)
            self.assertEqual(result.headers["location"], target)
            self.assertNotIn("hub_flow", self.client.cookies)
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)

    def test_google_signing_key_rotation(self):
        google._keys.put({"keys": [self.jwk | {"kid": "old"}]})
        token = self.token({"nonce": ["test"]})
        with patch("src.hub.google.request_json", return_value={"keys": [self.jwk]}) as fetch:
            for _ in range(2):
                claims = asyncio.run(google.verify_id_token(token, "test", "test-client"))
                self.assertEqual(claims["sub"], "user-1")
            fetch.assert_awaited_once()

        google._keys.put(None)
        with patch("src.hub.google.request_json", return_value={"keys": [self.jwk | {"kid": "other"}]}) as fetch:
            with self.assertRaises(auth.HTTPException) as error:
                asyncio.run(google.verify_id_token(token, "test", "test-client"))
            self.assertEqual(error.exception.status_code, 403)
            fetch.assert_awaited_once()

    def test_invalid_identity_claims_and_signature(self):
        for changes in [
            {"email_verified": False},
            {"email": " "},
            {"sub": ""},
            {"aud": "other"},
            {"iss": "https://attacker.example"},
            {"exp": 1},
            {"nonce": "wrong"},
            {"azp": "other"},
        ]:
            with self.subTest(changes=changes):
                query = self.start()
                response = self.finish(query, self.token(query, changes))
                self.assertEqual(response.headers["location"], "/?signin=failed")
                self.assertIsNone(self.client.get("/api/config").json()["user"])
        query = self.start()
        token = self.token(query)
        parts = token.split(".")
        parts[2] = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
        self.assertEqual(self.finish(query, ".".join(parts)).headers["location"], "/?signin=failed")

    def test_given_name_is_optional_and_saved_from_verified_claims(self):
        for given_name, expected in [(" Alex ", "Alex"), (None, ""), (123, "")]:
            with self.subTest(given_name=given_name):
                query = self.start()
                self.assertEqual(
                    self.finish(query, self.token(query, {"given_name": given_name})).status_code, 303
                )
                self.assertEqual(self.client.get("/api/config").json()["user"]["given_name"], expected)

    def test_invalid_membership_flag_cannot_grant_internal_access(self):
        token = auth.sign_token(
            {
                "sub": "external",
                "given_name": "",
                "email": "external@example.test",
                "internal": "false",
                "checked": int(time.time()),
            },
            CONFIG,
            "session",
            600,
        )
        self.client.cookies.set("hub_session", token)
        response = self.client.get("/api/config")
        self.assertIsNone(response.json()["user"])
        self.assertNotIn("set-cookie", response.headers)

    def test_session_requires_group_issuer(self):
        token = jwt.encode(
            {
                "kind": "session", "sub": "old", "exp": int(time.time()) + 600,
                "email": "old@example.test", "given_name": "", "internal": True, "checked": int(time.time()),
            },
            CONFIG.session_secret,
            algorithm="HS256",
        )
        self.assertIsNone(auth.verify_token(token, CONFIG, "session"))

    def test_protected_writes_require_origin_before_renewal(self):
        sign_in(self.client, lifetime=auth.SESSION_AGE - auth.RENEWAL_INTERVAL)
        for path in ("/api/album-links", "/api/uploads/start"):
            response = self.client.post(path, json={})
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("set-cookie", response.headers)
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_unknown_routes_do_not_require_sign_in(self):
        self.assertEqual(self.client.get("/api/missing").status_code, 404)

    def test_rolling_expiry_preserves_google_check(self):
        now = int(time.time())
        with patch("time.time", return_value=now):
            sign_in(self.client, age=3601, lifetime=auth.SESSION_AGE - auth.RENEWAL_INTERVAL + 1)
            self.assertNotIn("set-cookie", self.client.get("/api/config").headers)
        with patch("time.time", return_value=now + 1):
            response = self.client.get("/api/config")
            self.assertIn("Max-Age=7776000", response.headers["set-cookie"])
            claims = auth.verify_token(response.cookies["hub_session"], CONFIG, "session")
            assert claims is not None
            self.assertEqual(claims["checked"], now - 3601)
            self.assertEqual(claims["exp"], now + 1 + auth.SESSION_AGE)
            self.assertNotIn("set-cookie", self.client.get("/api/config").headers)

    def test_renewal_without_a_session_does_not_start_google_sign_in(self):
        response = self.client.get("/api/auth/login?renew=true", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/")
        self.assertNotIn("hub_flow", self.client.cookies)

    def test_google_recheck_is_required_and_bound_to_same_account(self):
        for outcome in ["ok", "wrong", "signed_out", "expired", "suspended"]:
            with self.subTest(outcome=outcome):
                sign_in(self.client, "user-1", age=86401)
                self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
                config = self.client.get("/api/config")
                self.assertTrue(config.json()["requires_reauthentication"])
                self.assertIsNone(config.json()["user"])
                self.assertNotIn("set-cookie", config.headers)
                response = self.client.get("/api/auth/login?renew=true&photos=true", follow_redirects=False)
                params = parse_qs(urlsplit(response.headers["location"]).query)
                self.assertEqual(params["prompt"], ["none"])
                self.assertEqual(params["login_hint"], ["user-1"])
                if outcome == "signed_out":
                    self.client.cookies.delete("hub_session")
                if outcome == "expired":
                    sign_in(self.client, "user-1", age=86401, lifetime=-1)
                if outcome == "suspended":
                    result = self.client.get(
                        "/api/auth/callback",
                        params={"error": "login_required", "state": params["state"][0]},
                        follow_redirects=False,
                    )
                else:
                    result = self.finish(
                        params, self.token(params, {"sub": "other"} if outcome == "wrong" else {})
                    )
                self.assertEqual(result.headers["location"], "/photos/" if outcome == "ok" else "/")
                self.assertEqual(
                    self.client.get("/api/events?year=2026").status_code, 200 if outcome == "ok" else 401
                )
                self.assertFalse(self.client.get("/api/config").json()["requires_reauthentication"])

    def test_old_callback_preserves_newer_sign_in(self):
        first = self.start()
        second = self.start()
        with patch("src.hub.google.request_json") as exchange:
            response = self.client.get(
                "/api/auth/callback",
                params={"state": first["state"][0], "code": "old"},
                headers={"Accept": "text/html"},
                follow_redirects=False,
            )
            self.assertEqual(response.headers["location"], "/?signin=failed")
            exchange.assert_not_awaited()
        self.assertEqual(self.finish(second, self.token(second)).status_code, 303)
        self.assertIsNotNone(self.client.get("/api/config").json()["user"])

    def test_stale_renewal_preserves_new_account(self):
        sign_in(self.client, "first", age=86401)
        login = self.client.get("/api/auth/login?renew=true", follow_redirects=False)
        query = parse_qs(urlsplit(login.headers["location"]).query)
        sign_in(self.client, "second")
        with patch("src.hub.google.request_json") as exchange:
            response = self.client.get(
                "/api/auth/callback", params={"state": query["state"][0], "code": "old"}, follow_redirects=False
            )
            self.assertEqual(response.headers["location"], "/")
            exchange.assert_not_awaited()
        self.assertNotIn("hub_flow", self.client.cookies)
        self.assertEqual(self.client.get("/api/config").json()["user"]["sub"], "second")

    def test_state_expiry_tampering_and_partial_configuration(self):
        for state in ("wrong", "bad\u00e9"):
            self.start()
            with patch("src.hub.google.request_json", AsyncMock()) as exchange:
                response = self.client.get(
                    "/api/auth/callback", params={"state": state, "code": "bad"}, follow_redirects=False
                )
                self.assertEqual(response.headers["location"], "/?signin=failed")
                exchange.assert_not_awaited()
        for value in [auth.sign_token({"hd": group.domain}, CONFIG, "session", -1), "tampered"]:
            self.client.cookies.set("hub_session", value)
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
        with patch.object(self.env, "SESSION_SECRET", ""):
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 503)

    def test_google_clock_skew_is_bounded(self):
        for changes, expected in [
            ({"iat": int(time.time()) + 30}, "/"),
            ({"iat": int(time.time()) + 120}, "/?signin=failed"),
            ({"nbf": int(time.time()) + 120}, "/?signin=failed"),
            ({"exp": int(time.time()) - 120}, "/?signin=failed"),
        ]:
            with self.subTest(changes=changes):
                query = self.start()
                self.assertEqual(self.finish(query, self.token(query, changes)).headers["location"], expected)

    def test_production_cookie_and_fixed_callback(self):
        with patch.object(self.env, "APP_ORIGIN", group.production_origin):
            response = self.client.get(
                "/api/auth/login", follow_redirects=False, headers={"Host": "attacker.example"}
            )
            cookie = response.headers["set-cookie"]
            self.assertTrue(cookie.startswith("__Host-hub_flow="))
            self.assertIn("Secure", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=lax", cookie)
            self.assertIn("Path=/", cookie)
            self.assertNotIn("Domain=", cookie)
            self.assertEqual(
                parse_qs(urlsplit(response.headers["location"]).query)["redirect_uri"],
                [group.production_origin + "/api/auth/callback"],
            )

    def test_validation_error_does_not_blame_domain_or_log_token(self):
        query = self.start()
        token = self.token(query, {"exp": 1})
        with patch("builtins.print") as log:
            response = self.finish(query, token)
        self.assertEqual(response.headers["location"], "/?signin=failed")
        log.assert_called_once_with("Google ID-token validation failed:", "ExpiredSignatureError")

    def test_invalid_service_account_never_sends_an_assertion(self):
        for email, key in [("", "invalid"), ("service@example.org", ""), ("service@example.org", "invalid")]:
            env = SimpleNamespace(GOOGLE_SERVICE_ACCOUNT_EMAIL=email, GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY=key)
            request = Request({"type": "http", "env": env})
            with self.subTest(email=email, key=key), patch.object(google, "request_json") as exchange:
                with self.assertRaises(auth.HTTPException) as error:
                    asyncio.run(google.access_token(request, "directory"))
                self.assertEqual(error.exception.status_code, 503)
                exchange.assert_not_awaited()

    def test_service_token_exchange_and_scope_cache(self):
        email = "service@example.org"
        key = self.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        env = SimpleNamespace(GOOGLE_SERVICE_ACCOUNT_EMAIL=email, GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY=key)
        request = Request({"type": "http", "env": env})
        with (
            patch.dict(google._tokens, clear=True),
            patch("src.hub.google.request_json", side_effect=[
                {"access_token": "first", "expires_in": 3600},
                {"access_token": "", "expires_in": 3600},
                {"access_token": "second", "expires_in": 3600},
            ]) as exchange,
        ):
            self.assertEqual(asyncio.run(google.access_token(request, "directory")), "first")
            assertion = exchange.await_args_list[0].args[1]["assertion"]
            claims = jwt.decode(assertion, self.key.public_key(), algorithms=["RS256"], audience=google.TOKEN_URL)
            self.assertEqual(claims["iss"], email)
            self.assertEqual(claims["scope"], "directory")
            self.assertEqual(asyncio.run(google.access_token(request, "directory")), "first")
            with self.assertRaises(auth.HTTPException) as error:
                asyncio.run(google.access_token(request, "drive"))
            self.assertEqual(error.exception.status_code, 502)
            self.assertEqual(asyncio.run(google.access_token(request, "drive")), "second")

    def test_google_errors_do_not_expose_upstream_details(self):
        for failure in (
            http.HttpResponse(404, b"private"),
            http.HttpResponse(200, b"private"),
            http.HttpResponse(200, b"\xff"),
            http.HttpResponse(200, b"[]"),
            TimeoutError("private"),
        ):
            query = self.start()
            with self.subTest(failure=failure), patch("src.hub.http.request", side_effect=[failure]):
                result = self.client.get(
                    "/api/auth/callback",
                    params={"state": query["state"][0], "code": "test"},
                    follow_redirects=False,
                )
                self.assertEqual(result.headers["location"], "/?signin=failed")
                self.assertNotIn("private", result.text)

    def test_missing_directory_member_denies_access(self):
        query = self.start()
        token = self.token(query, {"hd": None})
        with (
            patch("src.hub.google.access_token", AsyncMock(return_value="token")),
            patch("src.hub.http.request", side_effect=[
                http.HttpResponse(200, json.dumps({"id_token": token}).encode()), http.HttpResponse(404, b"")
            ]),
        ):
            result = self.client.get(
                "/api/auth/callback",
                params={"state": query["state"][0], "code": "test"},
                follow_redirects=False,
            )
        self.assertEqual(result.headers["location"], "/?signin=denied")

    def test_external_membership_and_daily_removal(self):
        member = {"type": "USER", "id": "user-1", "status": "ACTIVE"}
        external = {"email": "volunteer@gmail.com", "hd": None}
        query = self.start()
        with (
            patch("src.hub.google.access_token", AsyncMock(return_value="directory-token")),
            patch(
                "src.hub.google.request_json", side_effect=[{"id_token": self.token(query, external)}, member]
            ) as google,
        ):
            result = self.client.get(
                "/api/auth/callback",
                params={"state": query["state"][0], "code": "test"},
                follow_redirects=False,
            )
        self.assertEqual(result.headers["location"], "/")
        self.assertEqual(
            google.await_args.args[0],
            f"https://admin.googleapis.com/admin/directory/v1/groups/{group.volunteers_group}/members/user-1",
        )
        self.assertEqual(google.await_args.kwargs["bearer"], "directory-token")
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 200)
        with patch("src.hub.auth.CHECK_INTERVAL", 0):
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
            login = self.client.get("/api/auth/login?renew=true", follow_redirects=False)
            query = parse_qs(urlsplit(login.headers["location"]).query)
            with patch("src.hub.google.volunteer_member", AsyncMock(return_value=False)) as lookup:
                result = self.finish(query, self.token(query, external))
            lookup.assert_awaited_once()
            self.assertEqual(result.headers["location"], "/?signin=denied")
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)

    def test_external_denial_and_directory_failure(self):
        member = {"type": "USER", "id": "user-1", "status": "ACTIVE"}
        for record in [
            {},
            member | {"id": "other"},
            member | {"type": "GROUP"},
            member | {"status": "SUSPENDED"},
            auth.HTTPException(502, "Unavailable"),
        ]:
            with self.subTest(record=record), patch("src.hub.google.access_token", AsyncMock(return_value="token")):
                query = self.start()
                token = self.token(query, {"hd": "other.org"})
                with patch("src.hub.google.request_json", side_effect=[{"id_token": token}, record]):
                    result = self.client.get(
                        "/api/auth/callback",
                        params={"state": query["state"][0], "code": "test"},
                        follow_redirects=False,
                    )
                target = "/?signin=failed" if isinstance(record, Exception) else "/?signin=denied"
                self.assertEqual(result.headers["location"], target)
                self.assertIsNone(self.client.get("/api/config").json()["user"])
                self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
