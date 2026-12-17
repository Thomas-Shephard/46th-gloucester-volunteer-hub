import asyncio
import base64
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Request
from test_auth import ENV, hub_client, sign_in

from src.hub import captions, http
from src.hub.config import LOCAL


class CaptionTests(unittest.TestCase):
    def setUp(self):
        env = SimpleNamespace(CLOUDFLARE_ACCOUNT_ID="a" * 32, CLOUDFLARE_AI_TOKEN="token")
        self.request = Request({"type": "http", "env": env})
        self.enterContext(patch.object(captions, "image_payload", return_value="{}"))

    def test_standalone_caption_endpoint_removed(self):
        client = hub_client(SimpleNamespace(**ENV), headers={"Origin": LOCAL})
        sign_in(client)
        for path in ("/api/captions", "/api/batches/preview", "/api/uploads"):
            self.assertEqual(client.post(path).status_code, 404)

    def test_daily_quota_is_distinct_from_temporary_capacity(self):
        for code, status in [(3036, 429), (3040, 503)]:
            response = http.HttpResponse(429, b'{"errors":[{"code":%d}]}' % code)
            with (
                patch("src.hub.http.request", return_value=response),
                self.assertRaises(HTTPException) as error,
            ):
                asyncio.run(captions.suggest(self.request, b"\xff\xd8\xffpreview"))
            self.assertEqual(error.exception.status_code, status)

    def test_valid_output_and_graceful_failures(self):
        preview = base64.b64encode(b"\xff\xd8\xffpreview").decode()
        for status, body, expected in [
            (
                200,
                '{"success":true,"result":{"response":"Building stick shelters."}}',
                "building stick shelters",
            ),
            (200, '{"success":true,"result":{"response":"Rope climbing"}}', "rope climbing"),
            (
                200,
                '{"success":true,"result":{"response":"Playing soccer outdoors"}}',
                "playing football outdoors",
            ),
            (
                200,
                '{"success":true,"result":{"response":"Playing games at camp"}}',
                "playing games at camp",
            ),
            (
                200,
                '{"success":true,"result":{"response":"Building shelters in the woods"}}',
                "building shelters in the woods",
            ),
            (200, '{"success":true,"result":{"response":"Climbing"}}', None),
            (200, '{"success":true,"result":{"response":"Four people outdoors"}}', None),
            (200, '{"success":true,"result":{"response":"4 people outdoors"}}', None),
            (429, "{}", None),
            (200, '{"success":true,"result":{"response":"Too many words in this sentence"}}', None),
            (200, "invalid", None),
        ]:
            with (
                self.subTest(status=status, body=body),
                patch(
                    "src.hub.http.request",
                    AsyncMock(return_value=http.HttpResponse(status, body.encode())),
                ),
            ):
                if expected:
                    self.assertEqual(asyncio.run(captions.suggest(self.request, preview)), expected)
                else:
                    with self.assertRaises(HTTPException) as error:
                        asyncio.run(captions.suggest(self.request, preview))
                    self.assertEqual(error.exception.status_code, 503)
        with patch("src.hub.http.request", AsyncMock()) as remote:
            for invalid in ["AAAA", "!!!!", base64.b64encode(b"\xff\xd8\xff" + b"x" * 150000).decode()]:
                with self.assertRaises(HTTPException) as error:
                    asyncio.run(captions.suggest(self.request, invalid))
                self.assertEqual(error.exception.status_code, 422)
            remote.assert_not_awaited()
