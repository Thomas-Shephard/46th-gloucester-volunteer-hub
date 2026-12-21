import json
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from helpers import ENV, hub_client, sign_in

from src.hub import http, scoutworks
from src.hub.group import group

EVENT = {"id": "camp", "title": "Camp", "startsAt": "2026-10-01T12:00:00Z", "endsAt": None, "sections": []}


def page(events, cursor=None):
    return http.HttpResponse(200, json.dumps({"data": events, "nextCursor": cursor}).encode())


class ScoutworksTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(scoutworks, "_events_cache", {}))
        self.fetch = self.enterContext(patch.object(http, "request", return_value=page([EVENT])))
        self.env = SimpleNamespace(**ENV, SCOUTWORKS_API_KEY="test")
        self.client = hub_client(self.env)
        sign_in(self.client)

    def test_missing_oauth_settings_prevent_event_fetch(self):
        client = hub_client(SimpleNamespace(SCOUTWORKS_API_KEY="private-key"))
        self.assertEqual(client.get("/api/events?year=2026").status_code, 503)
        self.fetch.assert_not_awaited()

    def test_event_year_must_be_between_founding_and_current_year(self):
        current = datetime.now(scoutworks.LONDON).year
        for year in (group.founding_year - 1, current + 1):
            self.assertEqual(self.client.get(f"/api/events?year={year}").status_code, 422)
        self.fetch.assert_not_awaited()
        for year in (group.founding_year, current):
            self.assertEqual(self.client.get(f"/api/events?year={year}").status_code, 200)

    def test_missing_key_disables_events(self):
        self.client.get("/api/events?year=2026")
        del self.env.SCOUTWORKS_API_KEY
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 503)
        self.fetch.assert_awaited_once()

    def test_events_are_cached_by_year_and_require_sign_in(self):
        self.env.SCOUTWORKS_API_KEY = "private-key"
        self.client.get("/api/events?year=2025")
        self.client.get("/api/events?year=2026")
        result = self.client.get("/api/events?year=2026")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.fetch.await_count, 2)
        self.assertEqual(
            self.fetch.await_args_list[-1].kwargs["headers"]["Authorization"], "Bearer private-key"
        )
        self.assertNotIn("private-key", result.text)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/events?year=2026").status_code, 401)

    def test_expired_events_are_refetched(self):
        with patch.object(scoutworks, "time") as clock:
            clock.monotonic.return_value = 0
            self.client.get("/api/events?year=2026")
            clock.monotonic.return_value = 300
            self.fetch.return_value = page([])
            self.assertEqual(self.client.get("/api/events?year=2026").json(), {"events": []})

    def test_pagination_returns_unique_events_newest_first(self):
        later = {
            **EVENT,
            "id": "trip",
            "title": "Trip",
            "startsAt": "2026-12-01T12:00:00Z",
            "endsAt": "2026-12-01T14:00:00Z",
        }
        self.fetch.side_effect = [page([EVENT], "next page"), page([EVENT, later])]
        result = self.client.get("/api/events?year=2026")
        self.assertEqual(result.json()["events"], [later, EVENT])
        url = urlsplit(self.fetch.await_args_list[1].args[0])
        self.assertEqual(url.geturl().split("?")[0], "https://api.scoutworks.app/api/v1/events")
        params = parse_qs(url.query)
        self.assertEqual(params["cursor"], ["next page"])
        self.assertEqual(params["from"], ["2026-01-01T00:00:00+00:00"])
        self.assertEqual(params["to"], ["2027-01-01T00:00:00+00:00"])

    def test_incomplete_results_are_not_cached(self):
        for failure in (
            TimeoutError(),
            http.HttpResponse(200, b'{"data": []}'),
            page([{**EVENT, "startsAt": "2026-10-01T12:00:00"}]),
            page([{k: v for k, v in EVENT.items() if k != "endsAt"}]),
            page([], "repeat"),
        ):
            with self.subTest(failure=failure):
                self.fetch.side_effect = [page([EVENT], "repeat"), failure, page([])]
                self.assertEqual(self.client.get("/api/events?year=2026").status_code, 502)
        self.assertEqual(self.client.get("/api/events?year=2026").json(), {"events": []})

    def test_upstream_errors_are_safe_and_retry_header_survives(self):
        for status, expected in [(401, 503), (403, 503), (429, 503), (500, 502)]:
            self.fetch.return_value = http.HttpResponse(status, b"sensitive upstream text")
            result = self.client.get("/api/events?year=2026")
            self.assertEqual(result.status_code, expected)
            self.assertNotIn("sensitive", result.text)
            if status in (401, 403):
                self.assertIn("contact a group admin", result.json()["detail"])
            else:
                self.assertIn("Please try again later.", result.json()["detail"])
            if status == 429:
                self.assertEqual(result.headers["retry-after"], "60")
