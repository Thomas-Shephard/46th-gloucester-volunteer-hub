import asyncio
import base64
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_auth import CONFIG, sign_in

from src import auth, captions
from src.app import app


class CaptionTests(unittest.TestCase):
    def test_standalone_caption_endpoint_removed(self):
        with patch.dict("os.environ", CONFIG):
            client = TestClient(app, base_url=auth.LOCAL, headers={"Origin": auth.LOCAL})
            sign_in(client)
            for path in ("/api/captions", "/api/batches/preview", "/api/uploads"):
                self.assertEqual(client.post(path).status_code, 404)

    def test_daily_quota_is_distinct_from_temporary_capacity(self):
        request = SimpleNamespace(scope={})
        with patch("src.captions.settings", return_value=["a" * 32, "token"]):
            for code, status in [(3036, 429), (3040, 503)]:
                response = SimpleNamespace(status_code=429, text='{"errors":[{"code":%d}]}' % code)
                with (
                    patch("httpx.AsyncClient.post", return_value=response),
                    self.assertRaises(HTTPException) as error,
                ):
                    asyncio.run(captions.suggest(request, b"\xff\xd8\xffpreview"))
                self.assertEqual(error.exception.status_code, status)

    def test_valid_output_and_graceful_failures(self):
        request = SimpleNamespace(scope={})
        preview = base64.b64encode(b"\xff\xd8\xffpreview").decode()
        with patch("src.captions.settings", return_value=["a" * 32, "secret"]):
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
                        "httpx.AsyncClient.post",
                        AsyncMock(return_value=SimpleNamespace(status_code=status, text=body)),
                    ),
                ):
                    if expected:
                        self.assertEqual(asyncio.run(captions.suggest(request, preview)), expected)
                    else:
                        with self.assertRaises(HTTPException) as error:
                            asyncio.run(captions.suggest(request, preview))
                        self.assertEqual(error.exception.status_code, 503)
            with patch("httpx.AsyncClient.post", AsyncMock()) as remote:
                for invalid in ["AAAA", "!!!!", base64.b64encode(b"\xff\xd8\xff" + b"x" * 150000).decode()]:
                    with self.assertRaises(HTTPException) as error:
                        asyncio.run(captions.suggest(request, invalid))
                    self.assertEqual(error.exception.status_code, 422)
                remote.assert_not_awaited()
