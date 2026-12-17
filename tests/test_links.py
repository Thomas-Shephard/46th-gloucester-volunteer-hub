import unittest
from types import SimpleNamespace
from unittest.mock import patch

from helpers import ENV, hub_client, sign_in

from src.hub.group import group, volunteer_links


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.env = SimpleNamespace(**ENV)
        self.client = hub_client(self.env)

    def test_private_links_require_sign_in(self):
        self.env.GROUP_INCIDENT_FORM_URL = "https://example.org/report"
        self.assertNotIn(self.env.GROUP_INCIDENT_FORM_URL, self.client.get("/api/config").text)
        self.assertEqual(self.client.get("/api/links").status_code, 401)

    def test_signed_in_volunteers_see_the_configured_links(self):
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = "archive"
        self.env.GROUP_INCIDENT_FORM_URL = "https://example.org/report?name=a%20b#start"
        self.env.ACTIVITY_NOTIFICATION_FORM_URL = "https://example.org/activity"
        sign_in(self.client)
        with patch.object(group, "name", "Example"):
            response = self.client.get("/api/links")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        groups = response.json()
        archive = "https://drive.google.com/drive/folders/archive"
        self.assertIn(archive, [url for _, url, _ in groups["Example"]])
        urls = [url for items in groups.values() for _, url, _ in items]
        self.assertIn(self.env.GROUP_INCIDENT_FORM_URL, urls)
        self.assertIn(self.env.ACTIVITY_NOTIFICATION_FORM_URL, urls)

    def test_invalid_form_is_omitted_without_hiding_other_links(self):
        self.env.ACTIVITY_NOTIFICATION_FORM_URL = "https://example.org/activity"
        sign_in(self.client)
        expected = self.client.get("/api/links").json()
        urls = [url for items in expected.values() for _, url, _ in items]
        self.assertIn(self.env.ACTIVITY_NOTIFICATION_FORM_URL, urls)
        self.assertNotIn("https://drive.google.com/drive/folders/", urls)

        invalid = (
            "",
            "../bad",
            "https:bad",
            "http://example.org",
            "https://",
            "https://user:pass@example.org",
        )
        for url in invalid:
            with self.subTest(url=url):
                self.env.GROUP_INCIDENT_FORM_URL = url
                response = self.client.get("/api/links")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), expected)

    def test_local_links_use_the_current_origin(self):
        links = volunteer_links(archive_url="/calendar/", incident_form_url=None, activity_form_url=None)
        self.assertIn("/calendar/", [url for _, url, _ in links[group.name]])

        for url in ("//example.org", "/\\example.org", "/\t/example.org", "javascript:alert(1)"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                volunteer_links(archive_url=url, incident_form_url=None, activity_form_url=None)
