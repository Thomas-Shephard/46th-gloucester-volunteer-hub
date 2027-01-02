import base64
import hashlib
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import ANY, patch
from urllib.parse import parse_qs, urlsplit

import jwt
from fastapi import HTTPException
from fastapi.routing import iter_route_contexts
from helpers import CONFIG, ENV, JWK, create_id_token, hub_client, sign_in

from src.hub import auth, google
from src.hub.app import app
from src.hub.config import LOCAL
from src.hub.group import group

PROTECTED_URL = "/api/links"


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.env = SimpleNamespace(**ENV)
        self.client = hub_client(self.env)
        self.enterContext(patch.object(google, "_keys", (time.monotonic() + 300, {"keys": [JWK]})))

    def start_login(self, **params):
        response = self.client.get("/api/auth/login", params=params, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        return parse_qs(urlsplit(response.headers["location"]).query)

    def callback(self, state, **params):
        return self.client.get(
            "/api/auth/callback", params={"state": state, **params}, follow_redirects=False
        )

    def complete_login(self, query, **claims):
        token = create_id_token(query["nonce"][0], **claims)
        with patch.object(google, "request_json", return_value={"id_token": token}):
            return self.callback(query["state"][0], code="test-code")

    def test_pkce_verifier_matches_login_challenge(self):
        query = self.start_login()
        self.assertEqual(query["redirect_uri"], [LOCAL + "/api/auth/callback"])
        self.assertNotIn("hd", query)
        self.assertEqual(query["scope"], ["openid email profile"])
        self.assertEqual(query["code_challenge_method"], ["S256"])

        token = create_id_token(query["nonce"][0])
        with patch.object(google, "request_json", return_value={"id_token": token}) as exchange:
            response = self.callback(query["state"][0], code="test-code")
        self.assertEqual(response.headers["location"], "/")
        exchange.assert_awaited_once()
        form = exchange.await_args_list[0].args[1]
        self.assertEqual(form["redirect_uri"], query["redirect_uri"][0])
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        self.assertEqual(query["code_challenge"], [challenge])

    def test_login_keeps_session_details_private(self):
        response = self.complete_login(self.start_login())
        self.assertEqual(response.status_code, 303)
        cookies = response.headers.get_list("set-cookie")
        session = next(cookie for cookie in cookies if cookie.startswith("hub_session="))
        self.assertIn("HttpOnly", session)
        self.assertNotIn("hub_flow", self.client.cookies)

        config = self.client.get("/api/config")
        self.assertEqual(config.json()["user"], {"sub": "user-1", "given_name": ""})
        self.assertNotIn(CONFIG.google_client_secret, config.text)
        self.assertNotIn(response.cookies["hub_session"], config.text)
        self.assertNotIn("set-cookie", config.headers)
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 200)

    def test_given_name_is_trimmed_or_empty(self):
        for given_name, expected in [(" Alex ", "Alex"), (None, ""), (123, "")]:
            with self.subTest(given_name=given_name):
                response = self.complete_login(self.start_login(), given_name=given_name)
                self.assertEqual(response.headers["location"], "/")
                self.assertEqual(self.client.get("/api/config").json()["user"]["given_name"], expected)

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

    def test_google_errors_skip_token_exchange(self):
        for error, target in [("access_denied", "/"), ("server_error", "/?signin=failed")]:
            with self.subTest(error=error), patch.object(google, "request_json") as exchange:
                query = self.start_login(return_to="/photos/")
                response = self.callback(query["state"][0], error=error)
                exchange.assert_not_awaited()
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers["location"], target)
                self.assertNotIn("hub_flow", self.client.cookies)
                self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)

    def test_invalid_state_skips_token_exchange(self):
        for state in ("wrong", "bad\u00e9"):
            with self.subTest(state=state), patch.object(google, "request_json") as exchange:
                self.start_login()
                response = self.callback(state, code="bad")
                self.assertEqual(response.headers["location"], "/?signin=failed")
                exchange.assert_not_awaited()

    def test_old_callback_preserves_newer_sign_in(self):
        first = self.start_login()
        second = self.start_login()
        with patch.object(google, "request_json") as exchange:
            response = self.callback(first["state"][0], code="old")
            self.assertEqual(response.headers["location"], "/?signin=failed")
            exchange.assert_not_awaited()
        self.complete_login(second)
        self.assertIsNotNone(self.client.get("/api/config").json()["user"])

    def test_invalid_identity_claims_are_rejected(self):
        for changes in [
            {"email_verified": False},
            {"email": " "},
            {"sub": ""},
            {"sub": 123},
            {"email_verified": "true"},
            {"aud": "other"},
            {"iss": "https://attacker.example"},
            {"nonce": "wrong"},
            {"azp": "other"},
        ]:
            with self.subTest(changes=changes):
                query = self.start_login()
                response = self.complete_login(query, **changes)
                self.assertEqual(response.headers["location"], "/?signin=failed")
                self.assertIsNone(self.client.get("/api/config").json()["user"])

    def test_invalid_signature_is_rejected(self):
        query = self.start_login()
        token = create_id_token(query["nonce"][0])
        header, payload, signature = token.split(".")
        signature = ("A" if signature[0] != "A" else "B") + signature[1:]
        with patch.object(
            google, "request_json", return_value={"id_token": f"{header}.{payload}.{signature}"}
        ):
            response = self.callback(query["state"][0], code="test-code")
        self.assertEqual(response.headers["location"], "/?signin=failed")
        self.assertIsNone(self.client.get("/api/config").json()["user"])

    def test_expired_token_keeps_credentials_out_of_logs(self):
        query = self.start_login()
        email = "private@example.org"
        token = create_id_token(query["nonce"][0], exp=1, email=email)

        with (
            patch.object(google, "request_json", return_value={"id_token": token}),
            redirect_stdout(StringIO()) as log,
        ):
            response = self.callback(query["state"][0], code="private-code")

        self.assertEqual(response.headers["location"], "/?signin=failed")
        output = log.getvalue()
        self.assertIn("ERR_JWT_EXPIRED", output)
        for secret in (token, email, "private-code", CONFIG.google_client_secret):
            self.assertNotIn(secret, output)

    def test_external_volunteer_loses_access_after_removal(self):
        external = {"sub": "guest-42", "email": "volunteer@example.org", "hd": None}
        query = self.start_login()
        token = create_id_token(query["nonce"][0], **external)
        member = {"type": "USER", "id": external["sub"], "status": "ACTIVE"}
        with (
            patch.object(google, "access_token", return_value="directory-token"),
            patch.object(google, "request_json", side_effect=[{"id_token": token}, member]),
        ):
            self.callback(query["state"][0], code="test-code")
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 200)

        with patch.object(auth, "CHECK_INTERVAL", 0):
            self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)
            with patch.object(google, "volunteer_member", return_value=False) as lookup:
                response = self.complete_login(self.start_login(renew=True), **external)
                lookup.assert_awaited_once_with(ANY, external["sub"])
        self.assertEqual(response.headers["location"], "/?signin=denied")
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)

    def test_external_non_member_is_denied(self):
        with patch.object(google, "volunteer_member", return_value=False):
            response = self.complete_login(self.start_login(return_to="/photos/"), hd="other.org")
        self.assertEqual(response.headers["location"], "/?signin=denied")
        self.assertIsNone(self.client.get("/api/config").json()["user"])

    def test_directory_failure_does_not_grant_access(self):
        with patch.object(google, "volunteer_member", side_effect=HTTPException(502)):
            response = self.complete_login(self.start_login(), hd="other.org")
        self.assertEqual(response.headers["location"], "/?signin=failed")
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)

    def test_changing_domain_or_volunteer_group_invalidates_sessions(self):
        sign_in(self.client)
        with patch.object(group, "domain", "new." + group.domain):
            self.assertIsNone(self.client.get("/api/config").json()["user"])
        with patch.object(group, "volunteers_group", "new-" + group.volunteers_group):
            self.assertIsNone(self.client.get("/api/config").json()["user"])

    def test_only_the_configured_domain_bypasses_membership_checks(self):
        previous = group.domain
        with (
            patch.object(group, "domain", "new." + previous),
            patch.object(google, "volunteer_member", return_value=False) as member,
        ):
            denied = self.complete_login(self.start_login(), hd=previous, email="leader@" + previous)
            self.assertEqual(denied.headers["location"], "/?signin=denied")
            member.assert_awaited_once_with(ANY, "user-1")

            member.reset_mock()
            self.complete_login(self.start_login())
            self.assertIsNotNone(self.client.get("/api/config").json()["user"])
            member.assert_not_awaited()

    def test_only_explicitly_public_routes_skip_authentication(self):
        public_routes = {
            (method, route.path)
            for route in iter_route_contexts(app.routes)
            if not any(dep.dependency is auth.require_user for dep in route.dependencies)
            for method in route.methods or ()
        }
        self.assertSetEqual(
            public_routes,
            {
                ("GET", "/api/config"),
                ("GET", "/api/auth/login"),
                ("GET", "/api/auth/callback"),
                ("POST", "/api/auth/logout"),
            },
        )

    def test_protected_routes_require_login(self):
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)
        self.assertIsNone(self.client.get("/api/config").json()["user"])

    def test_unknown_routes_do_not_require_sign_in(self):
        self.assertEqual(self.client.get("/api/missing").status_code, 404)

    def test_cross_origin_writes_are_rejected(self):
        sign_in(self.client)
        response = self.client.post("/api/auth/logout", headers={"Origin": "https://attacker.example"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 200)

    def test_protected_writes_require_origin_before_renewal(self):
        sign_in(self.client, lifetime=auth.SESSION_AGE - auth.RENEWAL_INTERVAL)
        for headers in ({}, {"Origin": "https://attacker.example"}):
            with self.subTest(headers=headers):
                response = self.client.post("/api/uploads/batch", headers=headers, json={})
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("set-cookie", response.headers)
                self.assertEqual(response.headers["cache-control"], "no-store")

    def test_logout_clears_session_and_pending_login(self):
        sign_in(self.client)
        self.start_login()
        response = self.client.post("/api/auth/logout", headers={"Origin": LOCAL})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("hub_flow", self.client.cookies)
        self.assertNotIn("hub_session", self.client.cookies)
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)

    def test_expired_session_is_rejected(self):
        sign_in(self.client, lifetime=-1)
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)

    def test_malformed_session_is_rejected(self):
        self.client.cookies.set("hub_session", "tampered")
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)

    def test_non_boolean_membership_is_rejected(self):
        sign_in(self.client, internal="false")
        response = self.client.get("/api/config")
        self.assertIsNone(response.json()["user"])
        self.assertNotIn("set-cookie", response.headers)

    def test_session_requires_group_issuer(self):
        token = jwt.encode(
            {
                "kind": "session",
                "sub": "old",
                "exp": int(time.time()) + 600,
                "email": "old@example.test",
                "given_name": "",
                "internal": True,
                "checked": int(time.time()),
            },
            CONFIG.session_secret,
            algorithm="HS256",
        )
        self.client.cookies.set("hub_session", token)
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)

    def test_rolling_expiry_preserves_google_check(self):
        issued = int(time.time())
        renewal = issued + auth.RENEWAL_INTERVAL
        with patch("time.time", return_value=issued) as clock:
            sign_in(self.client)

            clock.return_value = renewal - 1
            self.assertNotIn("set-cookie", self.client.get("/api/config").headers)

            clock.return_value = renewal
            response = self.client.get("/api/config")
            self.assertNotIn("set-cookie", self.client.get("/api/config").headers)

        self.assertIn(f"Max-Age={auth.SESSION_AGE}", response.headers["set-cookie"])
        claims = jwt.decode(
            response.cookies["hub_session"],
            CONFIG.session_secret,
            algorithms=["HS256"],
            issuer=group.session_issuer,
        )
        self.assertEqual(claims["checked"], issued)
        self.assertEqual(claims["exp"], renewal + auth.SESSION_AGE)

    def test_renewal_requires_a_session(self):
        response = self.client.get("/api/auth/login?renew=true", follow_redirects=False)
        self.assertEqual(response.headers["location"], "/")
        self.assertNotIn("hub_flow", self.client.cookies)

    def test_recheck_requires_the_original_account(self):
        for subject, expected in [("user-1", 200), ("other", 401)]:
            with self.subTest(subject=subject):
                sign_in(self.client, "user-1", age=auth.CHECK_INTERVAL)
                self.assertEqual(self.client.get(PROTECTED_URL).status_code, 401)
                config = self.client.get("/api/config")
                self.assertTrue(config.json()["requires_reauthentication"])
                self.assertIsNone(config.json()["user"])
                self.assertNotIn("set-cookie", config.headers)

                query = self.start_login(renew=True, return_to="/photos/")
                self.assertEqual(query["prompt"], ["none"])
                self.assertEqual(query["login_hint"], ["user-1"])
                response = self.complete_login(query, sub=subject)
                self.assertEqual(response.headers["location"], "/photos/" if expected == 200 else "/")
                self.assertEqual(self.client.get(PROTECTED_URL).status_code, expected)
                self.assertFalse(self.client.get("/api/config").json()["requires_reauthentication"])

    def test_stale_recheck_preserves_current_session(self):
        for outcome in ("signed_out", "expired", "switched"):
            with self.subTest(outcome=outcome), patch.object(google, "request_json") as exchange:
                sign_in(self.client, "first", age=auth.CHECK_INTERVAL)
                query = self.start_login(renew=True)
                if outcome == "switched":
                    sign_in(self.client, "second")
                elif outcome == "expired":
                    sign_in(self.client, "first", lifetime=-1)
                else:
                    self.client.cookies.delete("hub_session")

                response = self.callback(query["state"][0], code="old")
                self.assertEqual(response.headers["location"], "/")
                exchange.assert_not_awaited()
                self.assertNotIn("hub_flow", self.client.cookies)
                user = self.client.get("/api/config").json()["user"]
                if outcome == "switched":
                    self.assertEqual(user["sub"], "second")
                else:
                    self.assertIsNone(user)

    def test_failed_recheck_clears_the_session(self):
        sign_in(self.client, age=auth.CHECK_INTERVAL)
        query = self.start_login(renew=True)
        response = self.callback(query["state"][0], error="login_required")
        self.assertEqual(response.headers["location"], "/")
        self.assertNotIn("hub_session", self.client.cookies)
        self.assertFalse(self.client.get("/api/config").json()["requires_reauthentication"])

    def test_missing_session_secret_blocks_protected_routes(self):
        self.env.SESSION_SECRET = ""
        self.assertEqual(self.client.get(PROTECTED_URL).status_code, 503)

    def test_invalid_sign_in_settings(self):
        for env in (
            {},
            ENV | {"GOOGLE_CLIENT_ID": ""},
            ENV | {"GOOGLE_CLIENT_SECRET": ""},
            ENV | {"SESSION_SECRET": "x" * 31},
            ENV | {"APP_ORIGIN": "https://other.example"},
        ):
            with self.subTest(env=env):
                response = hub_client(SimpleNamespace(**env)).get("/api/config")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "Sign-in configuration is incomplete."})

    def test_signed_out_api_response_has_security_headers(self):
        response = self.client.get("/api/links")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers["x-robots-tag"], "noindex, nofollow")
        self.assertIn("form-action 'self'", response.headers["content-security-policy"])
        self.assertEqual(response.headers["permissions-policy"], "camera=(), microphone=(), geolocation=()")

    def test_login_preserves_the_local_path_and_query(self):
        target = "/photos/?event=a%26b&year=2024"
        query = self.start_login(return_to=target)
        self.assertNotIn("return_to", query)
        self.assertEqual(self.complete_login(query).headers["location"], target)

    def test_login_falls_back_to_home_for_unapproved_destinations(self):
        for target in (
            "https://example.org/photos/",
            "//example.org/photos/",
            "/\\example.org/photos/",
            "/api/auth/login",
            "/photos/../api/auth/login",
            "/photos/?album=" + "a" * 4096,
        ):
            with self.subTest(target=target):
                query = self.start_login(return_to=target)
                self.assertEqual(self.complete_login(query).headers["location"], "/")
