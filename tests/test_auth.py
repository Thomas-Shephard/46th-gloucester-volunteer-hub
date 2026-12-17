import json
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from src import auth
from src.app import app

CONFIG = {
    "GOOGLE_CLIENT_ID": "test-client",
    "GOOGLE_CLIENT_SECRET": "test-secret",
    "SESSION_SECRET": "test-session-secret-" * 3,
    "APP_ORIGIN": auth.LOCAL,
}


def sign_in(client, sub="leader", age=0, lifetime=600, internal=True, email=None):
    value = auth.seal(
        {
            "sub": sub,
            "email": email or "leader@" + auth.DOMAIN,
            "given_name": "",
            "internal": internal,
            "checked": int(time.time()) - age,
        },
        CONFIG,
        "volunteer",
        lifetime,
    )
    client.cookies.set("photo_session", value, domain="localhost.local", path="/")


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key())) | {"kid": "test-key"}

    def setUp(self):
        self.enterContext(patch("src.app.events_for", return_value=[]))
        self.env = patch.dict("os.environ", CONFIG)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app, base_url=auth.LOCAL)
        auth._keys = (time.monotonic() + 300, [self.jwk])
        self.addCleanup(setattr, auth, "_keys", (0, []))

    def start(self):
        response = self.client.get("/api/auth/login", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        query = parse_qs(urlsplit(response.headers["location"]).query)
        self.assertEqual(query["redirect_uri"], [auth.LOCAL + "/api/auth/callback"])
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
            "hd": auth.DOMAIN,
            "email": "leader@" + auth.DOMAIN,
            "email_verified": True,
            "nonce": query["nonce"][0],
        }
        claims.update(changes or {})
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "test-key"})

    def finish(self, query, token):
        with patch("src.auth.google_json", AsyncMock(return_value={"id_token": token})):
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

    def test_sign_in_gate_session_csrf_and_logout(self):
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
        self.assertTrue(self.client.get("/api/config").json()["login_enabled"])
        query = self.start()
        response = self.finish(query, self.token(query))
        self.assertEqual(response.status_code, 303)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertEqual(self.client.get("/api/config").json()["user"]["sub"], "user-1")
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
        self.assertEqual(
            self.client.post("/api/auth/logout", headers={"Origin": auth.LOCAL}).status_code, 200
        )
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)

    def test_group_access_and_links_follow_configuration(self):
        endpoint = "/api/config?hub=true"
        self.assertEqual(self.client.get(endpoint).json()["links"], {})
        sign_in(self.client)
        previous = auth.DOMAIN
        other = "elsewhere.test" if previous == "example.test" else "example.test"
        with (
            patch("src.auth.DOMAIN", other),
            patch("src.auth.VOLUNTEERS", "team@example.test"),
            patch("src.group.LINKS", {"Example": [("Shop", "https://example.test/", "shop")]}),
        ):
            self.assertIsNone(self.client.get(endpoint).json()["user"])
            query = self.start()
            with patch("src.auth.volunteer_member", return_value=False) as member:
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
            with patch("src.auth.VOLUNTEERS", "new-team@example.test"):
                self.assertIsNone(self.client.get(endpoint).json()["user"])

    def test_browser_cancellation_and_failed_sign_in(self):
        for error, target in [("access_denied", "/"), ("server_error", "/?signin=failed")]:
            query = self.start()
            with patch("src.auth.google_json", AsyncMock()) as exchange:
                result = self.client.get(
                    "/api/auth/callback",
                    headers={"Accept": "text/html"},
                    params={"state": query["state"][0], "error": error},
                    follow_redirects=False,
                )
                exchange.assert_not_awaited()
            self.assertEqual(result.status_code, 303)
            self.assertEqual(result.headers["location"], target)
            self.assertNotIn("photo_flow", self.client.cookies)
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)

    def test_invalid_identity_claims_and_signature(self):
        for changes in [
            {"email_verified": False},
            {"aud": "other"},
            {"iss": "https://attacker.example"},
            {"exp": 1},
            {"nonce": "wrong"},
            {"azp": "other"},
        ]:
            with self.subTest(changes=changes):
                query = self.start()
                self.assertEqual(self.finish(query, self.token(query, changes)).status_code, 403)
                self.assertIsNone(self.client.get("/api/config").json()["user"])
        query = self.start()
        token = self.token(query)
        parts = token.split(".")
        parts[2] = ("A" if parts[2][0] != "A" else "B") + parts[2][1:]
        self.assertEqual(self.finish(query, ".".join(parts)).status_code, 403)

    def test_given_name_is_optional_and_saved_from_verified_claims(self):
        for given_name, expected in [(" Alex ", "Alex"), (None, ""), (123, "")]:
            with self.subTest(given_name=given_name):
                query = self.start()
                self.assertEqual(
                    self.finish(query, self.token(query, {"given_name": given_name})).status_code, 303
                )
                self.assertEqual(self.client.get("/api/config").json()["user"]["given_name"], expected)
        old_session = auth.seal(
            {"sub": "old", "email": "leader@" + auth.DOMAIN, "hd": auth.DOMAIN}, CONFIG, "session", 600
        )
        self.client.cookies.clear()
        self.client.cookies.set("photo_session", old_session)
        self.assertIsNone(self.client.get("/api/config").json()["user"])

    def test_rolling_expiry_preserves_google_check(self):
        sign_in(self.client, age=3601, lifetime=120)
        before = auth.session_for(self.client, CONFIG)
        response = self.client.get("/api/config")
        self.assertIn("Max-Age=7776000", response.headers["set-cookie"])
        after = auth.session_for(self.client, CONFIG)
        self.assertEqual(after["checked"], before["checked"])
        self.assertGreater(after["exp"] - time.time(), 7775990)

    def test_google_recheck_is_required_and_bound_to_same_account(self):
        for outcome in ["ok", "wrong", "signed_out", "expired", "suspended"]:
            with self.subTest(outcome=outcome):
                sign_in(self.client, "user-1", age=86401)
                self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
                self.assertTrue(self.client.get("/api/config").json()["recheck"])
                response = self.client.get("/api/auth/login?renew=true&photos=true", follow_redirects=False)
                params = parse_qs(urlsplit(response.headers["location"]).query)
                self.assertEqual(params["prompt"], ["none"])
                self.assertEqual(params["login_hint"], ["user-1"])
                if outcome == "signed_out":
                    self.client.cookies.delete("photo_session")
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
                self.assertFalse(self.client.get("/api/config").json()["recheck"])

    def test_state_expiry_tampering_and_partial_configuration(self):
        self.start()
        with patch("src.auth.google_json", AsyncMock()) as exchange:
            self.assertEqual(self.client.get("/api/auth/callback?state=wrong&code=bad").status_code, 400)
            exchange.assert_not_awaited()
        for value in [auth.seal({"hd": auth.DOMAIN}, CONFIG, "session", -1), "tampered"]:
            self.client.cookies.set("photo_session", value)
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
        with patch.dict("os.environ", {"SESSION_SECRET": ""}):
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 503)

    def test_google_clock_skew_is_bounded(self):
        for changes, expected in [
            ({"iat": int(time.time()) + 30}, 303),
            ({"iat": int(time.time()) + 120}, 403),
            ({"nbf": int(time.time()) + 120}, 403),
            ({"exp": int(time.time()) - 120}, 403),
        ]:
            with self.subTest(changes=changes):
                query = self.start()
                self.assertEqual(self.finish(query, self.token(query, changes)).status_code, expected)

    def test_production_cookie_and_fixed_callback(self):
        with patch.dict("os.environ", {"APP_ORIGIN": auth.PRODUCTION}):
            response = self.client.get(
                "/api/auth/login", follow_redirects=False, headers={"Host": "attacker.example"}
            )
            self.assertIn("__Host-photo_flow=", response.headers["set-cookie"])
            self.assertIn("Secure", response.headers["set-cookie"])
            self.assertEqual(
                parse_qs(urlsplit(response.headers["location"]).query)["redirect_uri"],
                [auth.PRODUCTION + "/api/auth/callback"],
            )

    def test_validation_error_does_not_blame_domain_or_log_token(self):
        query = self.start()
        token = self.token(query, {"exp": 1})
        with patch("builtins.print") as log:
            response = self.finish(query, token)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("Workspace account", response.json()["detail"])
        log.assert_called_once_with("Google ID-token validation failed:", "ExpiredSignatureError")

    def test_external_membership_and_daily_removal(self):
        member = {"type": "USER", "id": "user-1", "status": "ACTIVE"}
        external = {"email": "volunteer@gmail.com", "hd": None}
        query = self.start()
        with (
            patch("src.auth.access_token", AsyncMock(return_value="directory-token")),
            patch(
                "src.auth.google_json", side_effect=[{"id_token": self.token(query, external)}, member]
            ) as google,
        ):
            result = self.client.get(
                "/api/auth/callback",
                params={"state": query["state"][0], "code": "test"},
                follow_redirects=False,
            )
        self.assertEqual(result.headers["location"], "/")
        self.assertEqual(
            google.await_args.args[1],
            f"https://admin.googleapis.com/admin/directory/v1/groups/{auth.VOLUNTEERS}/members/user-1",
        )
        self.assertEqual(google.await_args.kwargs["bearer"], "directory-token")
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 200)
        with patch("src.auth.CHECK_INTERVAL", 0):
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
            login = self.client.get("/api/auth/login?renew=true", follow_redirects=False)
            query = parse_qs(urlsplit(login.headers["location"]).query)
            with patch("src.auth.volunteer_member", AsyncMock(return_value=False)) as lookup:
                result = self.finish(query, self.token(query, external))
            lookup.assert_awaited_once()
            self.assertEqual(result.headers["location"], "/?signin=denied")
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)

    def test_external_denial_and_directory_failure(self):
        member = {"type": "USER", "id": "user-1", "status": "ACTIVE"}
        for record in [
            None,
            member | {"id": "other"},
            member | {"type": "GROUP"},
            member | {"status": "SUSPENDED"},
            auth.HTTPException(502, "Unavailable"),
        ]:
            with self.subTest(record=record), patch("src.auth.access_token", AsyncMock(return_value="token")):
                query = self.start()
                token = self.token(query, {"hd": "other.org"})
                with patch("src.auth.google_json", side_effect=[{"id_token": token}, record]):
                    result = self.client.get(
                        "/api/auth/callback",
                        params={"state": query["state"][0], "code": "test"},
                        follow_redirects=False,
                    )
                if isinstance(record, Exception):
                    self.assertEqual(result.status_code, 502)
                else:
                    self.assertEqual(result.headers["location"], "/?signin=denied")
                self.assertIsNone(self.client.get("/api/config").json()["user"])
                self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
