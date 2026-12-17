import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_auth import ENV, hub_client, sign_in

from src.hub import http
from src.hub.app import _events_cache


class ScoutworksTests(unittest.TestCase):
    def setUp(self):
        _events_cache.clear()
        self.addCleanup(_events_cache.clear)
        self.env = SimpleNamespace(**ENV, SCOUTWORKS_API_KEY="test")
        self.client = hub_client(self.env)

    def test_missing_oauth_settings_prevent_event_fetch(self):
        client = hub_client(SimpleNamespace(SCOUTWORKS_API_KEY="private-key"))
        with patch("src.hub.app.fetch_events", AsyncMock()) as fetch:
            self.assertEqual(client.get("/api/events?year=2026").status_code, 503)
            fetch.assert_not_awaited()

    def test_missing_key_never_returns_demo_events(self):
        del self.env.SCOUTWORKS_API_KEY
        sign_in(self.client)
        self.assertFalse(self.client.get("/api/config").json()["live_events_enabled"])
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 503)

    def test_live_cache_isolated_by_key_and_sign_in(self):
        event = {
            "id": "group-event",
            "title": "Group event",
            "startsAt": "2026-10-01T12:00:00Z",
            "sections": [],
        }
        page = {"data": [event], "nextCursor": None}
        self.env.SCOUTWORKS_API_KEY = "private-key"
        sign_in(self.client)
        with patch("src.hub.app.fetch_events", AsyncMock(return_value=page)) as fetch:
            result = self.client.get("/api/events?year=2026")
            self.assertEqual(result.status_code, 200)
            self.assertTrue(
                fetch.call_args.args[0].startswith("https://api.scoutworks.app/api/v1/events?")
            )
            self.assertEqual(fetch.call_args.args[1], "private-key")
            self.assertEqual(result.json()["events"], [{**event, "endsAt": None}])
            self.assertIn("status=published", fetch.call_args.args[0])
            self.client.get("/api/events?year=2026")
            self.assertEqual(fetch.await_count, 1)
            self.env.SCOUTWORKS_API_KEY = "replacement-key"
            self.client.get("/api/events?year=2026")
            self.assertEqual(fetch.await_count, 2)
            self.client.cookies.clear()
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)
            self.assertNotIn("private-key", result.text)

    def test_upstream_errors_are_safe_and_retry_header_survives(self):
        sign_in(self.client)
        for status, expected in [(401, 503), (403, 503), (429, 503), (500, 502)]:
            response = http.HttpResponse(status, b"sensitive upstream text")
            with patch("src.hub.http.request", AsyncMock(return_value=response)):
                result = self.client.get("/api/events?year=2026")
                self.assertEqual(result.status_code, expected)
                self.assertNotIn("sensitive", result.text)
                if status == 429:
                    self.assertEqual(result.headers["retry-after"], "60")

    def test_live_pagination_cache_and_unavailable(self):
        sign_in(self.client)
        event = {"id": "demo", "title": "Demo camp", "startsAt": "2026-10-01T12:00:00Z", "sections": []}
        fetch = AsyncMock(
            side_effect=[{"data": [event], "nextCursor": "next page"}, {"data": [], "nextCursor": None}]
        )
        with patch("src.hub.app.fetch_events", fetch):
            first = self.client.get("/api/events?year=2026")
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["events"][0]["id"], "demo")
            self.assertIn("cursor=next+page", fetch.call_args_list[1].args[0])
            self.client.get("/api/events?year=2026")
            self.assertEqual(fetch.await_count, 2)
        _events_cache.clear()
        with patch("src.hub.app.fetch_events", AsyncMock(side_effect=TimeoutError)):
            result = self.client.get("/api/events?year=2026")
            self.assertEqual(result.status_code, 502)
        with patch("src.hub.app.fetch_events", AsyncMock(return_value={"data": [], "nextCursor": "repeat"})):
            self.assertEqual(self.client.get("/api/events?year=2026").status_code, 502)
