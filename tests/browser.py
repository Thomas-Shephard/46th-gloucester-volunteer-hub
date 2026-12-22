import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

PUBLIC = Path(__file__).parents[1] / "public"


class BrowserTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(base_url="https://hub.test")
        self.addCleanup(self.page.close)
        self.page.route("**/*", self.serve_asset)

    def serve_asset(self, route):
        url = urlsplit(route.request.url)
        if url.netloc != "hub.test":
            route.abort()
            return

        asset = PUBLIC / url.path.lstrip("/")
        if url.path.endswith("/"):
            asset /= "index.html"

        asset = asset.resolve()
        if asset.is_relative_to(PUBLIC) and asset.is_file():
            route.fulfill(path=asset)
        else:
            route.abort()
