import unittest

from fastapi.testclient import TestClient

from src.app import app


class AppTests(unittest.TestCase):
    def test_api_docs_are_disabled(self):
        self.assertEqual(TestClient(app).get("/docs").status_code, 404)
