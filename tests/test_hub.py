from browser import BrowserTestCase
from playwright.sync_api import expect

from src.hub.group import volunteer_links

LINKS = volunteer_links(
    archive_url="/archive", incident_form_url="https://example.org/report", activity_form_url="/activity"
)


class HubTests(BrowserTestCase):
    def setUp(self):
        super().setUp()
        self.config: dict[str, object] = {"name": "Example", "user": {"given_name": "Alex"}}
        self.page.route("/api/config", lambda route: route.fulfill(json=self.config))
        self.page.route("/api/links", lambda route: route.fulfill(json=LINKS))
        self.login = self.page.get_by_role("link", name="Sign in with Google")
        self.search = self.page.get_by_role("searchbox")

    def test_signed_out_visitors_only_see_sign_in(self):
        self.config["user"] = None
        requests = []
        self.page.on("request", lambda request: requests.append(request.url))
        self.page.goto("/?from=home&signin=denied")
        expect(self.login).to_be_visible()
        self.page.keyboard.press("Tab")
        expect(self.login).to_be_focused()
        expect(self.login).to_have_attribute("href", "/api/auth/login")
        expect(self.page.get_by_text("another Google account")).to_be_visible()
        expect(self.page.get_by_role("heading", name="Example")).to_be_visible()
        expect(self.page).to_have_title("Volunteer Hub · Example")
        expect(self.search).to_be_hidden()
        self.assertNotIn("https://hub.test/api/links", requests)

    def test_reauthentication_redirects_to_google_login(self):
        self.config.update(user=None, requires_reauthentication=True)
        self.page.route("/api/auth/login?renew=true", lambda route: route.fulfill(body="Login"))
        self.page.goto("/")
        expect(self.page).to_have_url("https://hub.test/api/auth/login?renew=true")

    def test_expired_session_returns_to_sign_in(self):
        self.page.route("/api/links", lambda route: route.fulfill(status=401))
        self.page.goto("/")
        expect(self.login).to_be_visible()
        expect(self.search).to_be_hidden()

    def test_retry_recovers_from_startup_failures(self):
        for endpoint in ("/api/config", "/api/links"):
            with self.subTest(endpoint=endpoint):
                self.page.route(endpoint, lambda route: route.fulfill(status=503), times=1)
                self.page.goto("/")
                expect(self.page.get_by_text("Loading the Volunteer Hub")).to_be_hidden()
                self.page.get_by_role("link", name="Try again").click()
                expect(self.search).to_be_visible()

    def test_skip_link_focuses_search(self):
        self.page.goto("/")
        expect(self.search).to_be_visible()
        self.page.keyboard.press("Tab")
        self.page.keyboard.press("Enter")
        expect(self.search).to_be_focused()

    def test_directory_links_and_icons(self):
        self.page.goto("/")
        expect(self.page.get_by_role("heading", name="Welcome, Alex")).to_be_visible()
        expect(self.login).to_be_hidden()
        nav = self.page.get_by_role("navigation")
        for items in LINKS.values():
            for label, url, _ in items:
                link = nav.get_by_role("link", name=label)
                expect(link).to_have_attribute("href", url)
                self.assertGreater(
                    link.locator("svg path").evaluate("path => path.getTotalLength()"), 0, label
                )
                if url.startswith("/"):
                    self.assertIsNone(link.get_attribute("target"))
                else:
                    expect(link).to_have_attribute("target", "_blank")
                    expect(link).to_have_attribute("rel", "noopener noreferrer")

    def test_search_matches_heading_and_label_and_clears(self):
        links = {
            "Programme": [["Activity ideas", "/ideas", "ideas"], ["Calendar", "/calendar", "calendar"]],
            "Shop": [["Gift ideas", "/gifts", "shop"]],
        }
        self.page.route("/api/links", lambda route: route.fulfill(json=links))
        self.page.goto("/")
        nav = self.page.get_by_role("navigation")
        self.search.fill("programme IDEAS")
        expect(nav.get_by_role("link")).to_have_count(1)
        expect(nav.get_by_role("link", name="Activity ideas")).to_be_visible()
        expect(nav.get_by_role("heading", name="Shop")).to_be_hidden()
        self.search.fill("missing")
        expect(self.page.get_by_text("No matching links")).to_be_visible()
        expect(nav.get_by_role("heading")).to_have_count(0)
        self.search.clear()
        expect(self.page.get_by_text("No matching links")).to_be_hidden()
        expect(nav.get_by_role("link")).to_have_count(3)

    def test_sign_out_can_be_retried(self):
        self.page.route("/api/auth/logout", lambda route: route.fulfill(json={"signed_out": True}))
        self.page.route("/api/auth/logout", lambda route: route.fulfill(status=503), times=1)
        self.page.goto("/")
        button = self.page.get_by_role("button", name="Sign out")
        button.click()
        expect(self.page.get_by_text("Sign-out failed")).to_be_visible()
        expect(button).to_be_enabled()
        self.config["user"] = None
        with self.page.expect_request("/api/auth/logout") as logout:
            button.click()
        self.assertEqual(logout.value.method, "POST")
        expect(self.login).to_be_visible()
