import base64
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from browser import BrowserTestCase
from playwright.sync_api import FilePayload, expect

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
PHOTO: FilePayload = {"name": "walk.png", "mimeType": "image/png", "buffer": PNG}
OTHER_PHOTO: FilePayload = {
    "name": "other.png",
    "mimeType": "image/png",
    "buffer": (Path(__file__).parent / "fixtures" / "metadata.png").read_bytes(),
}
SESSION = {"receipt": "pending", "url": "/drive"}
VERIFIED = {"verified": True}
FOLDER_URL = "https://drive.google.com/drive/folders/test"
EVENT = {
    "id": "a&b",
    "title": "Camp",
    "startsAt": "2024-06-30T23:30:00Z",
    "endsAt": "2024-07-03T12:00:00Z",
    "sections": ["Cubs"],
}
EVENT_LINK = "/photos/?event=a%26b&year=2024"
ALBUM = {"name": "Picnic", "sections": ["Cubs"], "year": 1996, "date": None}
ALBUM_ID = "a" * 32
ALBUM_LINK = "/photos/?album=" + ALBUM_ID
SAVED = {"existing": "first", "title": "Walk", "startsAt": "2024-06-01T00:00:00Z", "sections": []}
REFRESHED = {**SAVED, "existing": "second", "title": "Hill walk"}


class PhotoTests(BrowserTestCase):
    def setUp(self):
        super().setUp()
        self.config: dict[str, object] = {
            "name": "Example",
            "user": {"sub": "leader"},
            "uploads_enabled": True,
            "extensions": [".png"],
            "max_file_bytes": 100000,
            "max_files": 10,
            "album_sections": ["Cubs", "Scouts", "Whole Group"],
            "founding_year": 1953,
        }
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": []}))
        self.page.route("/api/config", lambda r: r.fulfill(json=self.config))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [EVENT]}))

        self.page.route(
            "**/api/uploads/batch*",
            lambda r: r.fulfill(json={"album": "ticket", "access": "access", "folder_url": FOLDER_URL}),
        )
        self.upload = self.page.locator("#upload")
        self.photos_heading = self.page.locator("#photos-heading")
        self.summary = self.page.locator("#upload-summary")
        self.feedback = self.page.locator("#feedback")

    def mock_successful_upload(self):
        self.page.route("/api/uploads/start", lambda r: r.fulfill(json=SESSION))
        self.page.route("/drive", lambda r: r.fulfill(status=200))
        self.page.route("/api/uploads/complete", lambda r: r.fulfill(json=VERIFIED))

    def open_new_event(self):
        self.page.goto("/photos/")
        self.page.get_by_role("radio", name="New event").check()

    def test_shared_links_survive_login_and_renewal(self):
        self.page.route("**/api/auth/login?*", lambda r: r.fulfill(body="Login"))
        for target in ("/photos/", EVENT_LINK, ALBUM_LINK):
            for renew in (False, True):
                with self.subTest(target=target, renew=renew):
                    self.config.update(user=None, requires_reauthentication=renew)
                    self.page.goto(target, wait_until="commit")
                    self.page.wait_for_url("**/api/auth/login?**")
                    expected = {"return_to": [target]}
                    if renew:
                        expected["renew"] = ["true"]
                    self.assertEqual(parse_qs(urlsplit(self.page.url).query), expected)

    def test_startup_retry_reopens_the_picker(self):
        self.page.route("/api/config", lambda route: route.fulfill(status=503), times=1)
        self.page.goto("/photos/")
        self.page.get_by_role("alert").get_by_role("link", name="Try again").click()
        expect(self.page.get_by_role("searchbox")).to_be_visible()

    def test_skip_link_bypasses_photo_navigation(self):
        self.page.goto("/photos/")
        expect(self.page.get_by_role("heading", name="Upload photos")).to_be_visible()
        self.page.keyboard.press("Tab")
        self.page.keyboard.press("Enter")
        expect(self.page).to_have_url("https://hub.test/photos/")
        self.page.keyboard.press("Tab")
        expect(self.page.get_by_role("radio", name="Existing event")).to_be_focused()

    def test_sign_out_can_be_retried_on_mobile(self):
        self.page.set_viewport_size({"width": 375, "height": 667})
        requests = []
        self.page.route("/api/auth/logout", lambda r: r.fulfill(json={"signed_out": True}))
        self.page.route("/api/auth/logout", requests.append, times=1)
        self.page.goto("/photos/")
        button = self.page.get_by_role("button", name="Sign out")
        with self.page.expect_request("/api/auth/logout"):
            button.click()
        expect(button).to_be_disabled()
        requests[0].fulfill(status=503)
        error = self.page.get_by_role("alert").filter(has_text="Sign-out failed")
        expect(error).to_be_in_viewport()
        expect(button).to_be_enabled()
        button.click()
        expect(self.page).to_have_url("https://hub.test/")

    def test_cancelling_sign_out_keeps_the_selection_and_session(self):
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files(PHOTO)
        logouts = []

        def logout(route):
            logouts.append(route.request.method)
            route.fulfill(json={"signed_out": True})

        self.page.route("/api/auth/logout", logout)
        button = self.page.get_by_role("button", name="Sign out")
        self.page.once("dialog", lambda dialog: dialog.dismiss())
        button.click()
        expect(self.upload).to_be_enabled()
        expect(self.page.locator(".preview")).to_be_visible()
        self.assertFalse(logouts)
        self.page.once("dialog", lambda dialog: dialog.accept())
        button.click()
        expect(self.page).to_have_url("https://hub.test/")
        self.assertEqual(logouts, ["POST"])

    def test_shared_event_opens_the_summary_and_shares_the_same_link(self):
        other = {**EVENT, "id": "walk", "title": "Walk"}
        self.page.route(
            "**/api/events?year=2024",
            lambda r: r.fulfill(json={"events": [other, {**EVENT, "folder_url": FOLDER_URL}]}),
        )
        self.page.add_init_script("navigator.share = async ({url}) => window.shared = url")
        self.page.goto(EVENT_LINK + "&from=home#upload-heading")
        expect(self.page.get_by_role("heading", name="Camp")).to_be_visible()
        share = self.page.get_by_role("button", name="Share", exact=True)
        link = self.page.get_by_role("link", name="Open in Drive")
        expect(link).to_have_attribute("href", FOLDER_URL)
        share.click()
        self.assertEqual(self.page.evaluate("window.shared"), "https://hub.test" + EVENT_LINK)
        self.page.get_by_role("button", name="Change").click()
        expect(self.page).to_have_url("https://hub.test/photos/?from=home#upload-heading")
        expect(share).to_be_hidden()
        expect(self.page.get_by_role("spinbutton", name="Year")).to_have_value("2024")
        self.page.get_by_role("button", name="Walk").click()
        expect(link).to_be_hidden()

    def test_share_copies_the_link_when_native_sharing_is_unavailable(self):
        self.page.add_init_script("""
            navigator.share = undefined;
            navigator.clipboard.writeText = async url => window.copied = url;
        """)
        self.page.clock.install(time="2024-08-01T12:00:00Z")
        self.page.goto("/photos/")
        self.page.get_by_role("button", name="Camp").click()
        self.page.get_by_role("button", name="Share", exact=True).click()
        expect(self.page.locator("#link-status")).to_have_text("Link copied")
        self.assertEqual(self.page.evaluate("window.copied"), "https://hub.test" + EVENT_LINK)

    def test_share_offers_manual_copy_when_sharing_and_clipboard_access_fail(self):
        self.page.add_init_script("""
            const denied = async () => { throw new DOMException("Denied", "NotAllowedError"); };
            navigator.share = denied;
            navigator.clipboard.writeText = denied;
            window.prompt = (_, url) => window.prompted = url;
        """)
        self.page.goto(EVENT_LINK + "&from=home")
        self.page.get_by_role("button", name="Share", exact=True).click()
        self.assertEqual(self.page.evaluate("window.prompted"), "https://hub.test" + EVENT_LINK)

    def test_cancelling_share_leaves_the_clipboard_untouched_and_allows_retry(self):
        self.page.add_init_script("""
            window.attempts = [];
            navigator.share = async ({url}) => {
                attempts.push(url);
                if (attempts.length === 1) throw new DOMException("Cancelled", "AbortError");
            };
            navigator.clipboard.writeText = async () => attempts.push("clipboard");
            window.prompt = () => attempts.push("prompt");
        """)
        self.page.goto(EVENT_LINK)
        share = self.page.get_by_role("button", name="Share", exact=True)
        url = "https://hub.test" + EVENT_LINK
        share.click()
        expect(share).to_be_enabled()
        expect(self.page.locator("#link-status")).to_be_empty()
        self.assertEqual(self.page.evaluate("window.attempts"), [url])
        share.click()
        self.assertEqual(self.page.evaluate("window.attempts"), [url, url])

    def test_unavailable_event_link_allows_another_choice(self):
        self.page.goto("/photos/?event=missing&year=2024")
        expect(self.page.locator("#notice")).to_contain_text("Choose another event")
        self.page.get_by_role("button", name="Camp").click()
        expect(self.page.locator("#notice")).to_be_empty()
        expect(self.page).to_have_url("https://hub.test/photos/")

    def test_replacing_an_event_clears_the_failed_link(self):
        self.page.route("**/api/events?year=2024", lambda r: r.fulfill(status=503), times=1)
        walk = {**EVENT, "id": "walk", "title": "Walk", "startsAt": "2025-05-01T10:00:00Z", "endsAt": None}
        self.page.route("**/api/events?year=2025", lambda r: r.fulfill(json={"events": [walk]}))
        self.page.goto(EVENT_LINK)
        expect(self.page.locator("#events-status")).to_have_role("alert")
        expect(self.page).to_have_url("https://hub.test" + EVENT_LINK)
        year = self.page.get_by_role("spinbutton", name="Year")
        year.fill("2025")
        year.press("Tab")
        self.page.get_by_role("button", name="Walk").click()
        expect(self.page.get_by_role("heading", name="Walk")).to_be_visible()
        expect(self.page).to_have_url("https://hub.test/photos/")
        self.page.reload()
        expect(year).to_be_visible()

    def test_invalid_album_link_allows_a_new_event_while_events_load(self):
        delayed = []
        self.page.route("**/api/events?*", delayed.append)
        with self.page.expect_request("**/api/events?*"):
            self.page.goto("/photos/?album=invalid")
        expect(self.page.get_by_role("alert").filter(has_text="Ask for a new link")).to_be_visible()
        self.page.get_by_role("radio", name="New event").check()
        name = self.page.get_by_label("Event name", exact=True)
        name.fill("Camp")
        delayed[0].fulfill(json={"events": [EVENT]})
        expect(self.page.locator("#events-status")).to_be_empty()
        expect(name).to_be_visible()
        expect(name).to_have_value("Camp")

    def test_sharing_a_new_album_keeps_its_details_out_of_the_url(self):
        self.page.route("/api/album-links", lambda r: r.fulfill(json={"id": ALBUM_ID}))
        self.page.add_init_script("navigator.share = async ({url}) => window.shared = url")
        self.open_new_event()
        self.page.get_by_label("Event name", exact=True).fill("Picnic")
        self.page.get_by_label("I only know the year").check()
        self.page.get_by_role("combobox", name="Year").select_option("1996")
        self.page.get_by_label("Cubs", exact=True).check()
        share = self.page.get_by_role("button", name="Share", exact=True)
        self.page.get_by_role("button", name="Confirm event").click()
        expect(self.page.get_by_role("heading", name="Picnic")).to_be_visible()
        self.page.keyboard.press("Tab")
        expect(share).to_be_focused()
        with self.page.expect_request("/api/album-links") as request:
            self.page.keyboard.press("Enter")
        self.assertEqual(request.value.post_data_json, ALBUM)
        self.page.wait_for_function("window.shared")
        self.assertEqual(self.page.evaluate("window.shared"), "https://hub.test" + ALBUM_LINK)

    def test_shared_album_restores_an_editable_draft(self):
        self.page.route("/api/album-links/" + ALBUM_ID, lambda r: r.fulfill(json=ALBUM))
        self.page.goto(ALBUM_LINK)
        expect(self.page.get_by_role("heading", name="Picnic")).to_be_visible()
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.get_by_role("combobox", name="Year")).to_have_value("1996")
        expect(self.page.get_by_label("Cubs", exact=True)).to_be_checked()
        expect(self.page.get_by_label("Event name", exact=True)).to_have_value("Picnic")
        expect(self.page).to_have_url("https://hub.test/photos/")
        self.page.reload()
        expect(self.page.get_by_role("radio", name="New event")).to_be_visible()

    def test_editing_a_shared_album_preserves_its_start_date(self):
        album = {**ALBUM, "date": "1996-06-23"}
        self.page.route("/api/album-links/" + ALBUM_ID, lambda r: r.fulfill(json=album))
        self.page.goto(ALBUM_LINK)
        self.page.get_by_role("button", name="Change").click()
        date = self.page.get_by_label("Start date")
        expect(date).to_be_visible()
        expect(date).to_have_value(album["date"])

    def test_back_restores_a_shared_album_after_change(self):
        self.page.route("/api/album-links/" + ALBUM_ID, lambda r: r.fulfill(json=ALBUM))
        self.page.goto(ALBUM_LINK)
        self.page.get_by_role("button", name="Change").click()
        name = self.page.get_by_label("Event name", exact=True)
        name.fill("Another picnic")
        self.page.go_back()
        expect(self.page).to_have_url("https://hub.test" + ALBUM_LINK)
        expect(self.page.get_by_role("heading", name="Picnic")).to_be_visible()
        self.page.go_forward()
        expect(name).to_be_focused()
        expect(name).to_have_value("Another picnic")

    def test_back_reopens_a_shared_album_after_reloading_the_chooser(self):
        self.page.route("/api/album-links/" + ALBUM_ID, lambda r: r.fulfill(json=ALBUM))
        self.page.goto(ALBUM_LINK)
        self.page.get_by_role("button", name="Change").click()
        self.page.reload()
        expect(self.page.get_by_role("searchbox")).to_be_visible()
        self.page.go_back()
        expect(self.page.get_by_role("heading", name="Picnic")).to_be_visible()

    def test_changing_events_discards_a_pending_album_share(self):
        delayed = []
        self.page.route("/api/album-links/" + ALBUM_ID, lambda r: r.fulfill(json=ALBUM))
        self.page.route("/api/album-links", delayed.append)
        self.page.add_init_script("""
            window.shared = [];
            navigator.share = async ({url}) => shared.push(url);
            navigator.clipboard.writeText = async url => shared.push(url);
            window.prompt = (_, url) => shared.push(url);
        """)
        self.page.goto(ALBUM_LINK)
        share = self.page.get_by_role("button", name="Share", exact=True)
        with self.page.expect_request("/api/album-links"):
            share.click()
        self.page.get_by_role("button", name="Change").click()
        self.page.get_by_role("radio", name="Existing event").check()
        self.page.get_by_role("button", name="Camp").click()
        expect(share).to_be_disabled()
        share.press("Enter")
        delayed[0].fulfill(json={"id": ALBUM_ID})
        expect(share).to_be_enabled()
        self.assertEqual(self.page.evaluate("window.shared"), [])

    def test_failed_share_keeps_focus_and_shows_the_validation_message(self):
        self.page.route("/api/album-links/" + ALBUM_ID, lambda r: r.fulfill(json=ALBUM))
        error = {"detail": [{"type": "value_error", "msg": "Value error, Invalid date"}]}
        self.page.route("/api/album-links", lambda r: r.fulfill(status=422, json=error))
        self.page.goto(ALBUM_LINK)
        share = self.page.get_by_role("button", name="Share", exact=True)
        share.press("Enter")
        alert = self.page.get_by_role("alert").filter(has_text="Invalid date")
        expect(alert).to_be_visible()
        expect(alert).to_have_text("Invalid date")
        expect(share).to_be_focused()
        expect(share).to_be_enabled()

    def load_events_around_today(self, url="/photos/"):
        self.page.clock.install(time="2024-06-30T23:15:00Z")
        dates = [f"07-{day:02}" for day in range(8, 1, -1)] + [f"06-{day}" for day in range(30, 23, -1)]
        events = [
            {**EVENT, "id": day, "title": f"Walk {day}", "startsAt": f"2024-{day}T10:00:00Z", "endsAt": None}
            for day in dates
        ]
        events.insert(7, {**EVENT, "endsAt": None})
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": events}))
        self.page.goto(url)

    def test_event_list_opens_around_today_in_london(self):
        self.load_events_around_today()
        expect(self.page.get_by_text("Today · 1 July")).to_be_in_viewport()
        expect(self.page.get_by_text("Walk 06-30")).to_be_in_viewport()
        expect(self.page.get_by_text("Walk 07-02")).to_be_in_viewport()
        expect(self.page.locator("#events > :visible")).to_contain_text(
            ["Walk 06-30", "Today", "Camp", "Walk 07-02"]
        )

    def test_finished_hike_moves_above_today_while_camp_stays_below(self):
        self.page.clock.install(time="2024-07-02T09:45:00Z")
        walk = {**EVENT, "id": "walk", "title": "Walk", "startsAt": "2024-07-02T08:00:00Z", "endsAt": None}
        hike = {
            **EVENT,
            "id": "hike",
            "title": "Hike",
            "startsAt": "2024-07-01T14:00:00Z",
            "endsAt": "2024-07-02T10:00:00Z",
        }
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [walk, hike, EVENT]}))
        self.page.goto("/photos/")
        rows = self.page.locator("#events > :visible")
        expect(rows).to_contain_text(["Today", "Camp", "Hike", "Walk"])

        self.page.clock.fast_forward(30 * 60 * 1000)
        self.page.get_by_role("combobox", name="Month").select_option("07")
        expect(rows).to_contain_text(["Hike", "Today", "Camp", "Walk"])

    def test_ongoing_camp_is_available_in_both_months(self):
        self.page.clock.install(time="2024-07-01T12:00:00Z")
        camp = {**EVENT, "startsAt": "2024-06-29T09:00:00Z"}
        walk = {**EVENT, "id": "walk", "title": "Walk", "startsAt": "2024-06-30T08:00:00Z", "endsAt": None}
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [walk, camp]}))
        self.page.goto("/photos/")
        month = self.page.get_by_role("combobox", name="Month")
        month.select_option("06")
        buttons = self.page.get_by_role("group", name="Events", exact=True).get_by_role("button")
        expect(buttons).to_contain_text(["Camp", "Walk"])
        month.select_option("07")
        expect(buttons).to_have_count(1)
        expect(buttons).to_contain_text("Camp")
        month.select_option("")
        expect(self.page.locator("#events > :visible")).to_contain_text(["Walk", "Today", "Camp"])

    def test_changing_a_shared_event_opens_near_today(self):
        self.load_events_around_today(EVENT_LINK)
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.get_by_text("Today · 1 July")).to_be_in_viewport()

    def test_search_keeps_nearby_matches_and_keyboard_access_to_today(self):
        self.load_events_around_today()
        expect(self.page.get_by_text("Walk 07-02")).to_be_in_viewport()
        self.page.get_by_role("button", name="Walk 06-24").focus()
        expect(self.page.get_by_text("Walk 07-02")).not_to_be_in_viewport()
        search = self.page.get_by_role("searchbox")
        search.fill("walk")
        expect(self.page.get_by_text("Walk 06-30")).to_be_in_viewport()
        expect(self.page.get_by_text("Walk 07-02")).to_be_in_viewport()
        search.press("Tab")
        jump = self.page.get_by_role("button", name="Jump to today")
        expect(jump).to_be_focused()
        jump.press("Enter")
        self.page.keyboard.press("Tab")
        expect(self.page.get_by_role("button", name="Walk 07-02")).to_be_focused()

    def test_changing_year_loads_events_for_the_selected_year(self):
        self.page.clock.install(time="2025-01-01T12:00:00Z")
        self.page.route("**/api/events?year=2025", lambda r: r.fulfill(json={"events": []}))
        self.page.goto("/photos/")
        expect(self.page.locator("#events-status")).to_contain_text("No events")
        year = self.page.get_by_role("spinbutton", name="Year")
        year.fill("02024")
        with self.page.expect_request("**/api/events?year=2024"):
            year.press("Tab")
        expect(self.page.get_by_role("button", name="Camp")).to_be_visible()

    def test_previous_year_opens_at_the_first_event_in_tab_order(self):
        self.page.clock.install(time="2025-01-01T12:00:00Z")
        events = [
            {
                **EVENT,
                "id": str(m),
                "title": f"Walk {m}",
                "startsAt": f"2024-{m:02}-01T10:00:00Z",
                "endsAt": None,
            }
            for m in range(12, 0, -1)
        ]
        self.page.route("**/api/events?year=2024", lambda r: r.fulfill(json={"events": events}))
        self.page.goto("/photos/")
        year = self.page.get_by_role("spinbutton", name="Year")
        year.fill("2024")
        year.press("Tab")
        first = self.page.get_by_role("button", name="January Walk")
        expect(first).to_be_in_viewport()
        self.page.get_by_role("searchbox").press("Tab")
        expect(first).to_be_focused()

    def test_search_matches_all_words_across_event_and_section_in_any_order(self):
        self.page.goto("/photos/")
        search = self.page.get_by_role("searchbox")
        search.fill("cubs  CAMP")
        expect(self.page.get_by_role("button", name="Camp")).to_be_visible()
        search.fill("Cubs Walk")
        expect(self.page.get_by_role("button", name="Camp")).to_be_hidden()
        search.fill("Scouts Camp")
        expect(self.page.locator("#events-status")).to_have_text("No events found.")

    def test_event_filters_use_london_dates(self):
        self.page.goto("/photos/")
        self.page.get_by_role("combobox", name="Month").select_option("07")
        expect(self.page.get_by_role("button", name="Camp")).to_contain_text("1 \u2013 3 July")
        self.page.get_by_role("combobox", name="Month").select_option("06")
        expect(self.page.get_by_role("button", name="Camp")).to_be_hidden()

    def test_change_clears_the_event_warning_and_keeps_filters(self):
        self.page.clock.install(time="2024-06-01T12:00:00Z")
        self.page.goto("/photos/")
        search = self.page.get_by_role("searchbox")
        search.fill("camp")
        month = self.page.get_by_role("combobox", name="Month")
        month.select_option("07")
        self.page.get_by_role("button", name="Camp").click()
        warning = self.page.locator("#event-warning")
        expect(warning).to_contain_text("1 July 2024")
        self.page.get_by_role("button", name="Change").click()
        expect(warning).to_be_empty()
        expect(search).to_be_focused()
        expect(search).to_have_value("camp")
        expect(month).to_have_value("07")
        self.page.clock.set_system_time("2024-07-01T12:00:00Z")
        self.page.get_by_role("button", name="Camp").click()
        expect(self.page.get_by_role("heading", name="Camp")).to_be_visible()
        expect(warning).to_be_empty()

    def test_section_and_month_filters_find_saved_events(self):
        saved = {
            "existing": "ticket",
            "title": "Hill walk",
            "startsAt": "2024-06-01T00:00:00+01:00",
            "sections": ["Scouts"],
        }
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [EVENT, saved]}))
        self.page.goto("/photos/")
        self.page.get_by_role("searchbox").fill("scouts")
        month = self.page.get_by_role("combobox", name="Month")
        month.select_option("07")
        expect(self.page.locator("#events-status")).to_contain_text("No events")
        month.select_option("06")
        self.page.get_by_role("button", name="Hill walk").click()
        expect(self.page.get_by_role("heading", name="Hill walk")).to_be_visible()
        expect(self.page.get_by_role("button", name="Share", exact=True)).to_be_hidden()
        expect(self.page.locator("#destination-details")).to_contain_text("1 June 2024")

    def test_html_event_responses_show_retry_guidance(self):
        for status in (200, 502):
            with self.subTest(status=status):
                self.page.route(
                    "**/api/events?*",
                    lambda r, *, code=status: r.fulfill(
                        status=code, content_type="text/html", body="<h1>Unavailable</h1>"
                    ),
                    times=1,
                )
                self.page.goto("/photos/")
                expect(self.page.locator("#events-status")).to_have_text(
                    "Something went wrong. Please try again later."
                )

    def test_missing_event_name_stays_flagged_until_corrected(self):
        self.open_new_event()
        name = self.page.get_by_label("Event name", exact=True)
        name.press("Tab")
        error = self.page.locator("#album-error")
        expect(error).to_contain_text("Enter an event name")
        self.page.get_by_label("Cubs", exact=True).check()
        self.page.get_by_label("Start date").fill("2025-06-02")
        expect(error).to_contain_text("Enter an event name")
        expect(name).to_have_attribute("aria-invalid", "true")
        name.fill("Camp")
        expect(name).to_have_attribute("aria-invalid", "false")
        expect(error).to_be_empty()

    def test_back_keeps_a_dated_event_in_date_mode(self):
        self.open_new_event()
        cubs = self.page.get_by_label("Cubs", exact=True)
        cubs.check()
        date = self.page.get_by_label("Start date")
        date.fill("2000-03-03")
        self.page.get_by_role("link", name="Volunteer Hub").click()
        self.page.go_back()
        self.page.get_by_role("radio", name="New event").check()
        expect(self.page.get_by_label("I only know the year")).not_to_be_checked()
        cubs.check()
        expect(date).to_be_visible()
        expect(date).to_have_value("2000-03-03")

    def test_year_only_switch_puts_the_year_next_in_tab_order(self):
        self.open_new_event()
        self.page.get_by_label("I only know the year").press("Space")
        self.page.keyboard.press("Tab")
        expect(self.page.get_by_role("combobox", name="Year")).to_be_focused()

    def open_year_only_matches(self):
        match = {"existing": "ticket", "title": "Picnic", "sections": ["Cubs"], "year": 1996}
        self.page.route("**/api/album-matches?year=1996", lambda r: r.fulfill(json={"matches": [match]}))
        self.open_new_event()
        self.page.get_by_label("I only know the year").check()
        self.page.get_by_role("combobox", name="Year").select_option("1996")
        self.page.get_by_label("Cubs", exact=True).check()

    def test_year_only_event_needs_a_name_without_a_date(self):
        self.open_year_only_matches()
        separate = self.page.get_by_role("button", name="Create a separate event")
        expect(separate).to_be_disabled()
        name = self.page.get_by_label("Event name", exact=True)
        name.fill("1996-06-01 Summer camp")
        expect(self.page.locator("#album-error")).to_contain_text("Leave the date out")
        expect(separate).to_be_disabled()
        name.fill("Summer camp")
        separate.click()
        expect(self.page.locator("#destination-title")).to_have_text("Summer camp")
        expect(self.page.locator("#destination-details")).to_contain_text("1996")

    def test_year_only_match_can_be_chosen_without_a_new_name(self):
        self.open_year_only_matches()
        self.page.get_by_label("Event name", exact=True).focus()
        picnic = self.page.get_by_role("button", name="Picnic")
        picnic.focus()
        expect(self.page.locator("#album-error")).to_be_empty()
        picnic.press("Enter")
        change = self.page.get_by_role("button", name="Change")
        expect(change).to_have_accessible_description("Picnic Cubs · 1996")
        change.click()
        expect(self.page.get_by_role("combobox", name="Year")).to_have_value("1996")
        self.page.get_by_label("Cubs", exact=True).uncheck()
        expect(self.page.locator("#album-matches")).to_be_hidden()

    def test_browsing_months_waits_for_a_date_before_searching(self):
        self.open_new_event()
        self.page.get_by_label("Cubs", exact=True).check()
        date = self.page.get_by_label("Start date", exact=True)
        requests = []
        self.page.on("request", requests.append)
        date.focus()
        date.evaluate("input => input.showPicker()")
        self.page.keyboard.press("PageUp")
        self.page.keyboard.press("PageUp")
        expect(self.page.locator("#album-date:open")).to_be_visible()
        with self.page.expect_request("**/api/album-matches?day=*") as search:
            self.page.keyboard.press("Enter")
        searches = [r for r in requests if "/api/album-matches?" in r.url]
        self.assertEqual(searches, [search.value])
        self.assertTrue(search.value.url.endswith("?day=" + date.input_value()))

    def test_section_changes_filter_cached_matches(self):
        calls = []
        camp = {**SAVED, "title": "Camp", "sections": ["Cubs"], "year": 2024}
        walk = {
            "id": "walk",
            "title": "Walk",
            "startsAt": "2024-06-02T12:00:00Z",
            "sections": ["Scouts"],
            "year": 2024,
        }

        def matches(route):
            calls.append(route.request.url)
            route.fulfill(json={"matches": [camp, walk]})

        self.page.route("**/api/album-matches?day=2024-06-02", matches)
        self.open_new_event()
        cubs = self.page.get_by_label("Cubs", exact=True)
        cubs.check()
        self.page.get_by_label("Start date").fill("2024-06-02")
        results = self.page.get_by_role("group", name="Select an existing event")
        expect(results.get_by_role("button")).to_have_count(1)
        results.get_by_role("button", name="Camp").click()
        expect(self.page.locator("#destination-details")).to_contain_text("1 June 2024")
        change = self.page.get_by_role("button", name="Change")
        expect(change).to_be_focused()
        change.click()
        expect(self.page.get_by_label("Event name", exact=True)).to_be_focused()
        self.page.get_by_label("Whole Group", exact=True).check()
        expect(cubs).not_to_be_checked()
        expect(results.get_by_role("button")).to_have_count(2)
        results.get_by_role("button", name="Walk").click()
        expect(self.page.locator("#destination-title")).to_have_text("Walk")
        self.assertEqual(len(calls), 1)

    def open_drive_event_list(self):
        self.page.clock.install(time="2024-07-01T12:00:00Z")
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [REFRESHED]}))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [SAVED]}), times=1)
        self.page.goto("/photos/")

    def test_change_refreshes_expired_drive_choices_but_reuses_recent_results(self):
        self.open_drive_event_list()
        row = self.page.locator(".event")
        change = self.page.get_by_role("button", name="Change")
        row.click()
        change.click()
        row.click()
        expect(self.page.locator("#destination-title")).to_have_text("Walk")
        self.page.clock.fast_forward(61 * 60 * 1000)
        change.click()
        expect(row).to_contain_text("Hill walk")

    def test_forward_refreshes_an_expired_drive_album(self):
        self.open_drive_event_list()
        self.page.get_by_role("button", name="Walk").click()
        self.page.go_back()
        expect(self.page.get_by_role("searchbox")).to_be_visible()
        self.page.clock.fast_forward(61 * 60 * 1000)
        self.page.go_forward()
        expect(self.page.get_by_role("button", name="Hill walk")).to_be_visible()

    def test_idle_drive_choices_refresh_before_selection(self):
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [REFRESHED]}))
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [SAVED]}), times=1)

        def check_refresh(panel, focus_target):
            row = self.page.locator(panel).get_by_role("button")
            expect(row).to_contain_text("Walk")
            self.page.clock.fast_forward(61 * 60 * 1000)
            row.press("Enter")
            expect(row).to_contain_text("Hill walk")
            expect(self.page.locator(focus_target)).to_be_focused()
            expect(self.page.locator("#destination-summary")).to_be_hidden()

        self.open_drive_event_list()
        check_refresh("#events", "#search")
        self.page.get_by_role("radio", name="New event").check()
        self.page.get_by_label("Cubs", exact=True).check()
        self.page.get_by_label("Start date").fill("2024-06-01")
        check_refresh("#matching-events", "#album-name")

    def test_older_album_search_cannot_replace_the_current_result(self):
        delayed = []
        match = {**EVENT, "title": "Latest", "startsAt": "2024-07-02T12:00:00Z", "year": 2024}
        self.page.route("**/api/album-matches?day=2024-07-01", delayed.append)
        self.page.route("**/api/album-matches?day=2024-07-02", lambda r: r.fulfill(json={"matches": [match]}))
        self.open_new_event()
        self.page.get_by_label("Cubs", exact=True).check()
        date = self.page.get_by_label("Start date")
        with self.page.expect_request("**/api/album-matches?day=2024-07-01"):
            date.fill("2024-07-01")
        date.fill("2024-07-02")
        latest = self.page.get_by_role("button", name="Latest")
        expect(latest).to_be_visible()
        with self.page.expect_event("requestfinished", predicate=lambda req: "2024-07-01" in req.url):
            delayed[0].fulfill(json={"matches": []})
        latest.click()
        expect(self.page.locator("#destination-title")).to_have_text("Latest")

    def test_late_event_list_does_not_clear_a_match_in_new_album(self):
        pending = []
        self.page.route("**/api/events?*", lambda route: pending.append(route))
        match = {**EVENT, "year": 2024}
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [match]}))
        self.page.clock.install(time="2024-07-02T12:00:00Z")
        self.page.goto("/photos/")
        self.page.locator("#search").fill("unrelated")
        self.page.locator("#choose-new").check()
        self.page.locator("#choose-existing").check()
        self.page.locator("#choose-new").check()
        self.page.get_by_label("Cubs", exact=True).check()
        self.page.locator("#album-date").fill("2024-07-01")
        self.page.locator("#matching-events").get_by_text("Camp").click()
        self.page.locator("#files").set_input_files(PHOTO)
        self.assertEqual(len(pending), 1)
        pending[0].fulfill(json={"events": [EVENT]})
        expect(self.page.locator("#events-status")).to_have_text("No events found.")
        expect(self.page.locator("#new-album-panel")).to_be_hidden()
        expect(self.upload).to_be_enabled()

    def test_new_event_waits_for_match_check_before_confirmation(self):
        delayed = []
        lookup = "**/api/album-matches?day=2024-05-01"
        self.page.route(lookup, delayed.append)
        self.open_new_event()
        name = self.page.get_by_label("Event name", exact=True)
        name.fill("Woodland walk")
        self.page.get_by_label("Cubs", exact=True).check()
        date = self.page.get_by_label("Start date")
        with self.page.expect_request(lookup):
            date.fill("2024-05-01")
        confirm = self.page.get_by_role("button", name="Confirm event")
        expect(confirm).to_be_disabled()
        delayed[0].fulfill(json={"matches": []})
        confirm.click()
        expect(self.page.get_by_role("heading", name="Woodland walk")).to_be_visible()
        expect(name).to_be_hidden()
        self.page.get_by_role("button", name="Change").click()
        expect(name).to_have_value("Woodland walk")
        expect(date).to_have_value("2024-05-01")

    def test_failed_lookup_leaves_new_album_available(self):
        for status, message in [(401, "Sign-in expired"), (503, "Please try again later")]:
            with self.subTest(status=status):
                self.page.route(
                    "**/api/album-matches?*",
                    lambda r, *, code=status: r.fulfill(status=code, json={}),
                    times=1,
                )
                self.open_new_event()
                self.page.get_by_label("Event name", exact=True).fill("Camp")
                self.page.get_by_label("Cubs", exact=True).check()
                self.page.get_by_label("Start date").fill("2024-05-01")
                expect(self.page.locator("#match-status")).to_contain_text(message)
                self.page.get_by_role("button", name="Confirm event").click()
                expect(self.page.get_by_role("heading", name="Camp")).to_be_visible()
                expect(self.page.locator("#destination-details")).to_contain_text("Cubs · 1 May 2024")

    def assert_capture_metadata(self, jpeg):
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        self.assertIn(b"2025:06:23 13:42:20", jpeg)
        self.assertIn(b"+01:00", jpeg)
        self.assertNotIn(bytes.fromhex("01120003"), jpeg)
        self.assertNotIn(bytes.fromhex("88250004"), jpeg)
        self.assertNotIn(b"PRIVATE", jpeg)
        self.assertNotIn(b"TEST", jpeg)

    def test_jpeg_and_png_uploads_are_upright_with_only_capture_times(self):
        self.config["extensions"] = [".jpg", ".png"]
        self.mock_successful_upload()
        for ext in ("jpg", "png"):
            with self.subTest(ext=ext):
                self.page.goto(EVENT_LINK)
                self.page.locator("#files").set_input_files(
                    Path(__file__).parent / "fixtures" / f"metadata.{ext}"
                )
                with self.page.expect_request("/drive") as transfer:
                    self.upload.click()
                expect(self.photos_heading).to_have_text("1 photo uploaded")
                jpeg = transfer.value.post_data_buffer
                assert jpeg is not None
                self.assert_capture_metadata(jpeg)
                width, height, pixel = self.page.evaluate(
                    """async data => {
                      const bitmap = await createImageBitmap(new Blob([Uint8Array.from(data)]));
                      const ctx = new OffscreenCanvas(bitmap.width, bitmap.height).getContext("2d");
                      ctx.drawImage(bitmap, 0, 0);
                      return [bitmap.width, bitmap.height, [...ctx.getImageData(40, 60, 1, 1).data]];
                    }""",
                    list(jpeg),
                )
                self.assertEqual((width, height), (80, 120))
                red, green, blue, _ = pixel
                self.assertGreater(green, max(red, blue) + 80)

    def test_transparent_png_upload_has_a_white_background(self):
        self.page.goto("/")
        pixel = self.page.evaluate("""async () => {
          const { preparePhoto } = await import("/photos/image.js");
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = 1;
          const png = await new Promise(resolve => canvas.toBlob(resolve));
          const jpeg = await preparePhoto(new File([png], "clear.png"));
          const ctx = canvas.getContext("2d");
          ctx.drawImage(await createImageBitmap(jpeg), 0, 0);
          return [...ctx.getImageData(0, 0, 1, 1).data];
        }""")
        self.assertEqual(pixel, [255, 255, 255, 255])

    def test_heic_conversion_keeps_capture_time_and_skips_unsupported_files(self):
        self.config["extensions"] = [".heic", ".heif", ".png"]
        source = (Path(__file__).parent / "fixtures" / "metadata.heic").read_bytes()
        photo: FilePayload = {"name": "camp.HEIC", "mimeType": "image/heic", "buffer": source}
        unsupported: FilePayload = {"name": "other.heif", "mimeType": "image/heif", "buffer": b"bad"}
        self.mock_successful_upload()
        self.page.goto(EVENT_LINK)
        self.page.evaluate("""() => {
          const decode = window.createImageBitmap;
          window.createImageBitmap = file => decode(file.type === "image/heic" ? new ImageData(80, 120) : file);
        }""")
        self.page.locator("#files").set_input_files([unsupported, photo])
        with (
            self.page.expect_request("/api/uploads/start") as start,
            self.page.expect_request("/drive") as transfer,
        ):
            self.upload.click()
        expect(self.page.get_by_text("This browser can't open HEIC photos.", exact=False)).to_be_visible()
        expect(self.summary).to_have_text("1 uploaded")
        converted = start.value.post_data_json
        jpeg = transfer.value.post_data_buffer
        assert converted is not None and jpeg is not None
        self.assertEqual(transfer.value.method, "PUT")
        self.assertEqual(
            converted,
            {
                "album": "ticket",
                "index": 1,
                "size": len(jpeg),
                "original_sha256": hashlib.sha256(source).hexdigest(),
                "sha256": hashlib.sha256(jpeg).hexdigest(),
            },
        )
        self.assert_capture_metadata(jpeg)

    def test_date_warnings_follow_the_event_and_selected_photos(self):
        self.config["extensions"] = [".jpg", ".png"]
        source = (Path(__file__).parent / "fixtures" / "metadata.jpg").read_bytes()

        def photo(day: str) -> FilePayload:
            return {
                "name": day + ".jpg",
                "mimeType": "image/jpeg",
                "buffer": source.replace(b"2025:06:23 13:42:20", f"{day} 23:45:00".encode()),
            }

        walk = {**EVENT, "id": "walk", "title": "Walk", "endsAt": None}
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [EVENT, walk]}))
        self.page.goto(EVENT_LINK)
        warning = self.page.locator("#date-warning")
        photos = [photo(day) for day in ("2024:06:30", "2024:07:02", "2024:07:03", "2024:07:04")]
        self.page.locator("#files").set_input_files([*photos, PHOTO])
        expect(warning).to_contain_text("2 photos were taken")
        expect(self.page.get_by_label("Remove 2024:07:04.jpg")).to_have_accessible_description(
            "Taken outside the event dates"
        )
        self.page.get_by_role("button", name="Change").click()
        self.page.get_by_role("button", name="Walk").click()
        expect(warning).to_contain_text("1 photo was taken")
        self.page.go_back()
        self.page.go_forward()
        expect(warning).to_contain_text("1 photo was taken")
        self.page.get_by_label("Remove 2024:06:30.jpg").click()
        expect(warning).to_be_empty()
        expect(self.upload).to_have_text("Upload 4 photos")

    def test_shared_album_checks_only_the_known_year_or_start_date(self):
        for year, date, mismatch in (
            (2025, None, False),
            (2024, None, True),
            (2025, "2025-06-21", False),
            (2025, "2025-06-24", True),
        ):
            with self.subTest(year=year, date=date):
                album = {**ALBUM, "year": year, "date": date}
                self.page.route(
                    "/api/album-links/" + ALBUM_ID, lambda r, *, album=album: r.fulfill(json=album), times=1
                )
                self.page.goto(ALBUM_LINK)
                self.page.locator("#files").set_input_files(OTHER_PHOTO)
                expect(self.upload).to_have_text("Upload anyway" if mismatch else "Upload 1 photo")

    def test_clearing_during_date_check_ignores_late_results(self):
        self.page.goto(EVENT_LINK)
        self.page.evaluate("""() => {
          const read = Blob.prototype.arrayBuffer;
          Blob.prototype.arrayBuffer = async function () {
            Blob.prototype.arrayBuffer = read;
            await new Promise(resolve => window.finishRead = resolve);
            return read.call(this);
          };
        }""")
        self.page.locator("#files").set_input_files(OTHER_PHOTO)
        self.page.wait_for_function("typeof finishRead === 'function'")
        expect(self.upload).to_be_disabled()
        self.page.get_by_role("button", name="Clear").click()
        self.page.locator("#files").set_input_files(PHOTO)
        self.page.evaluate("finishRead()")
        expect(self.upload).to_be_enabled()
        expect(self.page.locator("#date-warning")).to_be_empty()
        expect(self.upload).to_have_text("Upload 1 photo")

    def test_recovered_photo_date_warns_before_upload(self):
        self.mock_successful_upload()
        self.page.goto(EVENT_LINK)
        self.page.evaluate("""() => {
          const read = Blob.prototype.arrayBuffer;
          Blob.prototype.arrayBuffer = async function () {
            Blob.prototype.arrayBuffer = read;
            throw new DOMException("Read interrupted", "NotReadableError");
          };
        }""")
        self.page.locator("#files").set_input_files([OTHER_PHOTO, {**PHOTO, "name": "bad.webp"}])
        warning = self.page.locator("#date-warning")
        expect(warning).to_contain_text("1 photo was taken")
        expect(self.feedback).to_contain_text("Skipped 1")
        self.page.get_by_role("button", name="Upload anyway").click()
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        expect(warning).to_be_empty()
        self.page.get_by_label("Add more").set_input_files(PHOTO)
        expect(self.upload).to_have_text("Upload 1 photo")
        expect(warning).to_be_empty()

    def test_add_photos_waits_for_selection_and_keeps_files_when_changing_events(self):
        walk = {**EVENT, "id": "walk", "title": "Walk"}
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [EVENT, walk]}))
        self.page.goto("/photos/")
        camp = self.page.get_by_role("button", name="Camp")
        photos = self.page.locator("#add-photos")
        expect(camp).to_be_visible()
        expect(photos).to_be_hidden()
        camp.click()
        expect(photos).to_be_visible()
        self.page.get_by_label("Choose photos").set_input_files(PHOTO)
        self.page.get_by_role("button", name="Change").click()
        expect(photos).to_be_hidden()
        self.page.get_by_role("radio", name="New event").check()
        expect(photos).to_be_hidden()
        self.page.get_by_role("radio", name="Existing event").check()
        self.page.get_by_role("button", name="Walk").click()
        expect(photos.get_by_role("button", name="Remove walk.png")).to_be_visible()
        expect(photos.get_by_role("button", name="Upload 1 photo")).to_be_enabled()
        photos.get_by_label("Add more").set_input_files(PHOTO)
        expect(photos.get_by_role("button", name="Upload 2 photos")).to_be_enabled()
        photos.get_by_role("button", name="Clear").click()
        expect(photos.get_by_label("Choose photos")).to_be_focused()

    def test_back_and_forward_keep_the_search_and_selected_photos(self):
        self.page.goto("/photos/")
        search = self.page.get_by_role("searchbox")
        search.fill("camp")
        self.page.get_by_role("button", name="Camp").click()
        self.page.locator("#files").set_input_files(PHOTO)
        self.page.get_by_label("Enlarge walk.png").click()
        self.page.go_back()
        expect(self.page.get_by_role("dialog")).to_be_hidden()
        expect(self.upload).to_be_enabled()
        self.page.go_back()
        expect(search).to_have_value("camp")
        expect(search).to_be_focused()
        self.page.go_forward()
        expect(self.page.get_by_role("heading", name="Camp")).to_be_visible()
        expect(self.page.get_by_label("Remove walk.png")).to_be_visible()
        self.page.go_forward()
        expect(self.page.get_by_role("dialog")).to_be_visible()

    def test_forward_after_removing_a_preview_still_allows_changing_events(self):
        self.page.goto("/photos/")
        self.page.get_by_role("button", name="Camp").click()
        self.page.locator("#files").set_input_files(PHOTO)
        self.page.get_by_label("Enlarge walk.png").click()
        self.page.keyboard.press("Escape")
        self.page.get_by_label("Remove walk.png").click()
        self.page.go_forward()
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.get_by_role("searchbox")).to_be_visible()

    def test_future_event_opens_at_start_without_reloading(self):
        self.page.clock.install(time="2024-06-30T23:29:00Z")
        self.page.goto(EVENT_LINK)
        photos = self.page.locator("#add-photos")
        warning = self.page.locator("#event-warning")
        expect(warning).to_contain_text("1 July 2024 at 00:30")
        expect(photos).to_be_hidden()
        self.page.clock.fast_forward(61000)
        expect(warning).to_be_empty()
        expect(photos).to_be_visible()
        photos.get_by_label("Choose photos").set_input_files(PHOTO)
        expect(self.upload).to_be_enabled()

    def test_unavailable_uploads_explain_why_files_cannot_be_selected(self):
        self.config["uploads_enabled"] = False
        self.page.goto(EVENT_LINK)
        expect(self.page.locator("#uploads-disabled")).to_be_visible()
        expect(self.page.locator("#files")).to_be_disabled()
        expect(self.page.locator("#dropzone")).to_be_hidden()
        expect(self.page.locator("#event-warning")).to_be_empty()

    def test_unsupported_format_does_not_block_other_photos(self):
        self.page.goto(EVENT_LINK)
        unsupported: FilePayload = {"name": "walk.webp", "mimeType": "image/webp", "buffer": b"unsupported"}
        self.page.locator("#files").set_input_files([unsupported, PHOTO])
        expect(self.feedback).to_contain_text("JPEG, PNG, HEIC or HEIF")
        expect(self.page.locator(".file-row")).to_have_count(1)
        expect(self.page.get_by_role("button", name="Remove walk.png")).to_be_visible()

    def test_selection_keeps_photos_at_the_size_and_count_limits(self):
        self.config.update(max_file_bytes=len(PNG), max_files=1)
        self.page.goto(EVENT_LINK)
        oversized: FilePayload = {**PHOTO, "name": "large.png", "buffer": PNG + b"x"}
        self.page.locator("#files").set_input_files([oversized, PHOTO])
        expect(self.feedback).to_contain_text("Skipped 1")
        expect(self.page.get_by_role("button", name="Remove walk.png")).to_be_visible()
        self.page.get_by_label("Add more").set_input_files({**PHOTO, "name": "extra.png"})
        expect(self.upload).to_have_text("Upload 1 photo")
        expect(self.page.get_by_role("button", name="Remove walk.png")).to_be_visible()

    def test_missing_image_module_offers_recovery_before_and_during_upload(self):
        self.page.route("/photos/image.js", lambda route: route.abort())
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files(PHOTO)
        message = "Couldn't load the photo tools. Reload the page and select your photos again."
        expect(self.feedback).to_have_text(message)
        self.upload.click()
        expect(self.feedback).to_have_text(message)
        expect(self.upload).to_be_enabled()
        expect(self.page.get_by_role("button", name="Remove walk.png")).to_be_visible()

    def test_moved_photo_can_be_removed_to_upload_the_rest(self):
        self.mock_successful_upload()
        self.page.goto(EVENT_LINK)
        with TemporaryDirectory() as directory:
            walk = Path(directory) / "walk.png"
            camp = Path(directory) / "camp.png"
            walk.write_bytes(PNG)
            camp.write_bytes(PNG)
            self.page.locator("#files").set_input_files([walk, camp])
            expect(self.page.locator(".preview")).to_have_count(2)
            walk.rename(Path(directory) / "moved.png")
            self.upload.click()
            expect(self.feedback).to_contain_text("Couldn't read walk.png")
            self.page.get_by_role("button", name="Remove walk.png").click()
            self.upload.click()
            expect(self.photos_heading).to_have_text("1 photo uploaded")

    def test_damaged_photo_never_starts_a_transfer(self):
        self.config["extensions"] = [".jpg"]
        self.page.goto(EVENT_LINK)
        starts = []
        self.page.on(
            "request",
            lambda request: starts.append(request.url) if request.url.endswith("/uploads/start") else None,
        )
        damaged: FilePayload = {
            "name": "broken.jpg",
            "mimeType": "image/jpeg",
            "buffer": bytes.fromhex("ffd8ffda0002ffd9"),
        }
        self.page.locator("#files").set_input_files(damaged)
        self.upload.click()
        expect(self.page.get_by_text("Couldn't read this photo", exact=False)).to_be_visible()
        self.assertFalse(starts)

    def test_new_album_appears_in_matches_and_existing_events_after_upload(self):
        self.page.clock.install(time="2024-07-01T12:00:00Z")
        self.open_new_event()
        self.page.get_by_label("Event name", exact=True).fill("Walk")
        self.page.get_by_label("Cubs", exact=True).check()
        self.page.get_by_label("Start date").fill("2024-06-01")
        self.page.get_by_role("button", name="Confirm event").click()
        self.mock_successful_upload()
        self.page.locator("#files").set_input_files(PHOTO)
        with self.page.expect_request("/api/uploads/batch") as batch:
            self.upload.click()
        album = {"name": "Walk", "sections": ["Cubs"], "date": "2024-06-01", "year": 2024}
        self.assertEqual(batch.value.post_data_json, {"album": album, "count": 1})
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        expect(self.page.get_by_role("button", name="Share", exact=True)).to_be_enabled()

        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [SAVED]}))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [SAVED]}))
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.locator("#matching-events")).to_contain_text("Walk")
        self.page.get_by_role("radio", name="Existing event").check()
        self.page.get_by_role("button", name="Walk").click()
        expect(self.page.get_by_label("Choose photos")).to_be_visible()

    def test_reselecting_an_expired_album_uses_a_fresh_ticket(self):
        self.page.clock.install(time="2024-07-01T12:00:00Z")
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [REFRESHED]}))
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [SAVED]}), times=1)
        self.page.route("/api/uploads/batch", lambda r: r.fulfill(status=403, json={"detail": "Expired"}))
        self.open_new_event()
        self.page.get_by_label("Cubs", exact=True).check()
        self.page.get_by_label("Start date").fill("2024-06-01")
        self.page.get_by_role("button", name="Walk").click()
        self.page.locator("#files").set_input_files(PHOTO)
        self.page.clock.fast_forward(61 * 60 * 1000)
        self.upload.click()
        expect(self.feedback).to_have_text("Expired")
        self.page.get_by_role("button", name="Change").click()
        self.page.get_by_role("button", name="Hill walk").click()
        with self.page.expect_request("/api/uploads/batch") as retry:
            self.upload.click()
        body = retry.value.post_data_json
        assert body is not None
        self.assertEqual(body["existing"], REFRESHED["existing"])

    def test_removing_a_photo_preserves_the_other_preview(self):
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files([PHOTO, {**PHOTO, "name": "second.png"}])
        expect(self.page.locator(".preview")).to_have_count(2)
        self.page.get_by_label("Remove walk.png").click()
        expect(self.page.get_by_label("Remove second.png")).to_be_focused()
        self.page.get_by_label("Enlarge second.png").click()
        self.page.get_by_role("img", name="second.png", exact=True).evaluate("image => image.decode()")
        self.page.get_by_text("Close", exact=True).click()
        self.page.locator("#clear").click()
        expect(self.page.locator(".file-row")).to_have_count(0)
        expect(self.upload).to_be_hidden()

    def test_network_failure_and_timeout_keep_the_selection_for_retry(self):
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files(PHOTO)
        self.page.route("**/api/uploads/batch*", lambda r: r.abort(), times=1)
        self.upload.click()
        expect(self.feedback).to_have_text("Check your connection and try again.")
        self.page.evaluate(
            "AbortSignal.timeout = () => AbortSignal.abort(new DOMException('', 'TimeoutError'))"
        )
        self.upload.click()
        expect(self.feedback).to_have_text("The request timed out. Please try again.")
        expect(self.upload).to_be_enabled()
        expect(self.page.locator(".file-row")).to_have_count(1)

    def test_expired_sign_in_pauses_the_queue_until_retry(self):
        starts = []

        def start(route):
            starts.append(route.request.post_data_json["index"])
            route.fulfill(status=401, json={})

        self.page.route("/api/uploads/start", start)
        self.page.goto(EVENT_LINK)
        photos: list[FilePayload] = [{**PHOTO, "buffer": PNG + bytes([i])} for i in range(6)]
        self.page.locator("#files").set_input_files(photos)
        self.upload.click()
        expect(self.feedback).to_contain_text("Sign-in expired")
        self.assertLessEqual(len(starts), 2)
        expect(self.photos_heading).to_have_text("6 photos remaining")

        self.page.route("/api/uploads/resume", lambda r: r.fulfill(json={"access": "fresh"}))
        self.page.route("/api/uploads/start", lambda r: r.fulfill(json={**VERIFIED, "duplicate": True}))
        self.upload.click()
        expect(self.photos_heading).to_have_text("6 duplicates skipped")
        expect(self.feedback).to_be_empty()

    def test_denied_upload_does_not_trigger_access_renewal(self):
        requests = []
        self.page.on("request", lambda r: requests.append(urlsplit(r.url).path))
        self.page.route(
            "/api/uploads/start", lambda r: r.fulfill(status=403, json={"detail": "Access denied."})
        )
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files(PHOTO)
        self.upload.click()
        expect(self.feedback).to_have_text("Access denied.")
        self.assertNotIn("/api/uploads/resume", requests)

    def test_failed_access_renewal_keeps_queued_photos_pending(self):
        self.page.route(
            "/api/uploads/start",
            lambda r: r.fulfill(status=403, headers={"X-Upload-Access": "expired"}, json={}),
        )
        self.page.route(
            "/api/uploads/resume",
            lambda r: r.fulfill(status=503, json={"detail": "Access check unavailable."}),
        )
        self.page.goto(EVENT_LINK)
        photos: list[FilePayload] = [{**PHOTO, "buffer": PNG + bytes([i])} for i in range(6)]
        self.page.locator("#files").set_input_files(photos)
        self.upload.click()
        expect(self.feedback).to_have_text("Access check unavailable.")
        expect(self.photos_heading).to_have_text("6 photos remaining")
        self.assertLessEqual(self.page.locator('[data-state="failed"]').count(), 2)

    def test_parallel_uploads_share_one_access_renewal(self):
        pending = []
        retries = []
        renewals = []

        def start(route):
            token = route.request.headers.get("x-upload-access")
            if token == "access":
                pending.append(route)
                if len(pending) == 2:
                    for initial in pending:
                        initial.fulfill(status=403, headers={"X-Upload-Access": "expired"}, json={})
                return
            retries.append((route.request.post_data_json["index"], token))
            route.fulfill(json={**VERIFIED, "duplicate": True})

        def renew(route):
            renewals.append(route.request.post_data_json)
            route.fulfill(json={"access": "fresh"})

        self.page.route("/api/uploads/start", start)
        self.page.route("/api/uploads/resume", renew)
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files([PHOTO, OTHER_PHOTO])
        self.upload.click()
        expect(self.photos_heading).to_have_text("2 duplicates skipped")
        self.assertEqual(renewals, [{"album": "ticket"}])
        self.assertCountEqual(retries, [(0, "fresh"), (1, "fresh")])

    def test_screen_lock_follows_visible_upload_and_releases_on_error(self):
        self.page.goto(EVENT_LINK)
        self.page.evaluate("""() => {
          window.locks = [];
          Object.defineProperty(navigator, "wakeLock", { value: { async request() {
            const lock = new EventTarget();
            lock.release = () => { lock.released = true; lock.dispatchEvent(new Event("release")); };
            locks.push(lock);
            return lock;
          }}});
        }""")
        self.page.locator("#files").set_input_files(PHOTO)
        pending = []
        self.page.route("**/api/uploads/batch*", pending.append)
        with self.page.expect_request("**/api/uploads/batch*"):
            self.upload.click()
        progress = self.page.get_by_role("progressbar")
        expect(progress).to_be_visible()
        self.page.evaluate("locks[0].release(); document.dispatchEvent(new Event('visibilitychange'))")
        pending[0].fulfill(status=503, json={"detail": "Unavailable"})
        expect(self.feedback).to_have_text("Unavailable")
        expect(progress).to_be_hidden()
        self.assertEqual(self.page.evaluate("locks.map(lock => lock.released)"), [True, True])

    def test_retry_reserves_one_slot_for_identical_files(self):
        starts = []

        def duplicate(route):
            starts.append(route.request)
            route.fulfill(json={**VERIFIED, "duplicate": True})

        self.page.route("/api/uploads/start", duplicate)
        self.page.route(
            "**/api/uploads/batch*", lambda r: r.fulfill(status=503, json={"detail": "Unavailable"}), times=1
        )
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files([PHOTO, {**PHOTO, "name": "copy.png"}])
        expect(self.page.locator(".preview")).to_have_count(2)
        self.upload.click()
        expect(self.feedback).to_have_text("Unavailable")
        with self.page.expect_request("**/api/uploads/batch*") as batch:
            self.upload.click()
        self.assertEqual(batch.value.url, "https://hub.test/api/uploads/batch?event_year=2024")
        self.assertEqual(batch.value.post_data_json, {"event_id": EVENT["id"], "count": 1})
        expect(self.photos_heading).to_have_text("2 duplicates skipped")
        expect(self.page.get_by_role("img", name="copy.png: duplicate")).to_be_visible()
        self.assertEqual(len(starts), 1)
        self.page.route(
            "**/api/uploads/batch*",
            lambda r: r.fulfill(json={"album": "second", "access": "fresh", "folder_url": FOLDER_URL}),
        )
        self.page.get_by_label("Add more").set_input_files([PHOTO, OTHER_PHOTO])
        with self.page.expect_request("**/api/uploads/batch*") as second:
            self.upload.click()
        self.assertEqual(second.value.post_data_json, {"event_id": EVENT["id"], "count": 2})
        expect(self.photos_heading).to_have_text("2 duplicates skipped")
        self.assertEqual([r.post_data_json["album"] for r in starts], ["ticket", "second", "second"])
        self.assertEqual([r.headers.get("x-upload-access") for r in starts], ["access", "fresh", "fresh"])

    def test_mixed_batch_counts_duplicates_and_links_to_the_selected_album(self):
        def start(route):
            if route.request.post_data_json["index"] == 0:
                route.fulfill(json={**VERIFIED, "duplicate": True})
            else:
                route.fulfill(json=SESSION)

        self.page.route("/api/uploads/start", start)
        self.page.route("/api/uploads/complete", lambda r: r.fulfill(json=VERIFIED))
        self.page.goto(EVENT_LINK)
        self.page.route("/drive", lambda r: r.fulfill(status=200))
        self.page.locator("#files").set_input_files([PHOTO, OTHER_PHOTO])
        self.page.get_by_role("button", name="Clear").press("Tab")
        skip = self.page.get_by_role("button", name="Skip to upload")
        expect(skip).to_be_focused()
        skip.press("Enter")
        expect(self.upload).to_be_focused()
        expect(self.upload).to_be_enabled()
        self.upload.press("Enter")
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        expect(self.page.get_by_label("Add more")).to_be_focused()
        expect(self.summary).to_have_text("1 duplicate skipped")
        expect(self.page.get_by_role("progressbar")).to_be_hidden()
        expect(self.upload).to_be_hidden()
        expect(self.page.locator(".preview")).to_have_count(2)
        expect(self.page.get_by_role("img", name="walk.png: duplicate")).to_be_visible()
        expect(self.page.get_by_role("img", name="other.png: uploaded")).to_be_visible()
        expect(self.page.get_by_role("link", name="Open in Drive")).to_have_attribute("href", FOLDER_URL)
        more = self.page.get_by_label("Add more")
        more.set_input_files([])
        expect(self.page.locator(".preview")).to_have_count(2)
        more.set_input_files(PHOTO)
        expect(self.page.locator(".preview")).to_have_count(1)
        expect(self.upload).to_have_text("Upload 1 photo")
        expect(self.summary).to_be_empty()

    def test_jumping_back_to_a_shared_album_clears_another_event_upload(self):
        self.mock_successful_upload()
        self.page.route("/api/album-links/" + ALBUM_ID, lambda r: r.fulfill(json=ALBUM))
        self.page.goto(ALBUM_LINK)
        self.page.get_by_role("button", name="Change").click()
        self.page.get_by_role("radio", name="Existing event").check()
        self.page.get_by_role("button", name="Camp").click()
        self.page.locator("#files").set_input_files(PHOTO)
        self.upload.click()
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        self.page.evaluate("history.go(-2)")
        expect(self.page.get_by_role("heading", name="Picnic")).to_be_visible()
        expect(self.photos_heading).to_have_text("Add photos")
        expect(self.page.get_by_label("Enlarge walk.png")).to_have_count(0)

    def go_back_during_upload(self):
        delayed = []
        self.mock_successful_upload()
        self.page.route("**/api/uploads/batch*", delayed.append)
        self.page.goto("/photos/")
        self.page.get_by_role("button", name="Camp").click()
        self.page.locator("#files").set_input_files(PHOTO)
        with self.page.expect_request("**/api/uploads/batch*"):
            self.upload.click()
        self.page.go_back()
        return delayed[0]

    def test_back_can_leave_a_failed_upload_after_warning(self):
        self.page.goto("/")
        batch = self.go_back_during_upload()
        self.page.route("/api/uploads/start", lambda r: r.fulfill(status=403))
        batch.fallback()
        expect(self.photos_heading).to_have_text("1 photo remaining")
        self.page.once("dialog", lambda dialog: dialog.accept())
        with self.page.expect_event("dialog") as warning:
            self.page.go_back()
        self.assertEqual(warning.value.type, "beforeunload")
        expect(self.page).to_have_url("https://hub.test/")

    def test_forward_keeps_the_shared_link_during_upload(self):
        self.mock_successful_upload()
        delayed = []
        self.page.route("**/api/uploads/batch*", delayed.append)
        self.page.goto(EVENT_LINK)
        self.page.get_by_role("button", name="Change").click()
        self.page.go_back()
        self.page.locator("#files").set_input_files(PHOTO)
        with self.page.expect_request("**/api/uploads/batch*"):
            self.upload.click()
        self.page.go_forward()
        delayed[0].fallback()
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        expect(self.page).to_have_url("https://hub.test" + EVENT_LINK)

    def test_change_after_navigating_back_and_forward_during_upload(self):
        batch = self.go_back_during_upload()
        self.page.go_forward()
        batch.fallback()
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.get_by_role("searchbox")).to_be_visible()

    def test_back_protects_an_active_batch_and_retry(self):
        batch = self.go_back_during_upload()
        self.page.route("/api/uploads/start", lambda r: r.fulfill(status=403), times=1)
        self.page.route("/api/uploads/resume", lambda r: r.fulfill(json={"access": "fresh"}))
        expect(self.page.get_by_role("button", name="Change")).to_be_disabled()
        batch.fallback()
        expect(self.photos_heading).to_have_text("1 photo remaining")
        self.page.go_forward()
        self.page.go_back()
        self.page.get_by_role("button", name="Retry").click()
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        self.page.get_by_label("Enlarge walk.png").click()
        self.page.go_back()
        expect(self.page.get_by_role("dialog")).to_be_hidden()
        expect(self.photos_heading).to_be_visible()
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.get_by_role("searchbox")).to_be_visible()

    def track_transfers(self):
        transfers = []

        def transfer(route):
            transfers.append(route.request.method)
            route.fulfill(status=200)

        self.page.route("/drive", transfer)
        return transfers

    def skip_retry_delays(self):
        self.page.evaluate("""
            window.retryDelays = [];
            const schedule = window.setTimeout;
            window.setTimeout = (callback, delay, ...args) => {
                if (delay !== 1000 && delay !== 2000) return schedule(callback, delay, ...args);
                window.retryDelays.push(delay);
                return schedule(callback, 0, ...args);
            };
        """)

    def test_start_and_verification_retry_automatically_without_resending_the_photo(self):
        transfers = self.track_transfers()
        self.page.route("/api/uploads/start", lambda r: r.fulfill(json=SESSION))
        self.page.route("/api/uploads/start", lambda r: r.fulfill(status=503), times=1)
        self.page.route("/api/uploads/start", lambda r: r.abort(), times=1)
        self.page.route("/api/uploads/complete", lambda r: r.fulfill(json=VERIFIED))
        self.page.route("/api/uploads/complete", lambda r: r.abort(), times=1)

        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files(PHOTO)
        self.skip_retry_delays()
        self.upload.click()
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        self.assertEqual(self.page.evaluate("window.retryDelays"), [1000, 2000, 1000])
        self.assertEqual(transfers, ["PUT"])
        expect(self.feedback).to_be_empty()

    def test_retry_verifies_the_existing_receipt_without_resending_the_photo(self):
        transfers = self.track_transfers()
        receipts = []

        def complete(route):
            receipts.append(route.request.post_data_json["receipt"])
            route.fulfill(json={"verified": len(receipts) == 2})

        self.page.route("/api/uploads/start", lambda r: r.fulfill(json=SESSION))
        self.page.route("/api/uploads/resume", lambda r: r.fulfill(json={"access": "fresh"}))
        self.page.route("/api/uploads/complete", complete)
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files(PHOTO)
        self.upload.click()
        expect(self.photos_heading).to_have_text("1 photo failed")
        self.page.get_by_role("button", name="Retry").click()
        expect(self.photos_heading).to_have_text("1 photo uploaded")
        self.assertEqual(receipts, ["pending", "pending"])
        self.assertEqual(transfers, ["PUT"])

    def test_verification_conflicts_show_one_message_and_allow_starting_over(self):
        message = "Could not verify this upload. Please check the album before retrying."
        self.page.route("/api/uploads/start", lambda r: r.fulfill(json=SESSION))
        self.page.route("/drive", lambda r: r.fulfill(status=200))
        self.page.route("/api/uploads/complete", lambda r: r.fulfill(status=409, json={"detail": message}))
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files([PHOTO, OTHER_PHOTO])
        self.upload.click()
        expect(self.photos_heading).to_have_text("2 photos failed")
        expect(self.feedback).to_have_text(message)
        self.page.get_by_role("button", name="Start over").click()
        expect(self.page.locator(".file-row")).to_have_count(0)
        expect(self.page.get_by_label("Choose photos")).to_be_focused()
        expect(self.page.get_by_role("button", name="Change")).to_be_enabled()
        expect(self.feedback).to_be_empty()

    def test_sign_in_expiry_preserves_verification_warnings(self):
        self.page.route("/api/uploads/start", lambda r: r.fulfill(json=SESSION))
        self.page.route("/drive", lambda r: r.fulfill(status=200))
        self.page.route("/api/uploads/complete", lambda r: r.fulfill(status=401, json={}))
        self.page.route(
            "/api/uploads/complete",
            lambda r: r.fulfill(status=409, json={"detail": "Check the album before retrying."}),
            times=1,
        )
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files([PHOTO, OTHER_PHOTO])
        self.upload.click()
        expect(self.feedback).to_contain_text("Sign-in expired")
        expect(self.feedback).to_contain_text("Check the album before retrying.")

    def test_retry_restarts_only_the_unfinished_transfer(self):
        starts = []
        transfers = []
        receipts = []

        def start(route):
            index = route.request.post_data_json["index"]
            starts.append(index)
            receipt = f"photo-{index}-attempt-{starts.count(index)}"
            route.fulfill(json={"url": f"/drive/{receipt}", "receipt": receipt})

        def transfer(route):
            receipt = route.request.url.rsplit("/", 1)[1]
            data = route.request.post_data_buffer
            if route.request.method == "PUT" and data:
                transfers.append((receipt, data))
            route.fulfill(status=404 if receipt == "photo-1-attempt-1" else 200)

        def complete(route):
            receipt = route.request.post_data_json["receipt"]
            receipts.append(receipt)
            if receipt == "photo-1-attempt-1":
                route.fulfill(status=409, json={})
            else:
                route.fulfill(json=VERIFIED)

        self.page.route("/api/uploads/start", start)
        self.page.route("/api/uploads/resume", lambda r: r.fulfill(json={"access": "fresh"}))
        self.page.route("/drive/*", transfer)
        self.page.route("/api/uploads/complete", complete)
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files([PHOTO, {**PHOTO, "name": "copy.png"}, OTHER_PHOTO])
        self.upload.click()
        expect(self.photos_heading).to_have_text("1 photo failed")
        expect(self.summary).to_have_text("1 uploaded · 1 duplicate skipped")
        expect(self.page.locator(".preview")).to_have_count(3)
        expect(self.page.locator('[data-state="failed"]')).to_have_count(1)
        expect(self.upload).to_have_text("Retry")
        expect(self.upload).to_be_focused()
        expect(self.page.locator("#files")).to_be_disabled()
        expect(self.feedback).to_be_empty()
        expect(self.page.get_by_role("button", name="Change")).to_be_disabled()
        with self.page.expect_request("/api/uploads/start") as retry:
            self.upload.click()
        self.assertEqual(retry.value.headers.get("x-upload-access"), "fresh")
        expect(self.photos_heading).to_have_text("2 photos uploaded")
        expect(self.summary).to_have_text("1 duplicate skipped")
        expect(self.page.locator('[data-state="uploaded"]')).to_have_count(2)
        self.assertEqual(receipts, ["photo-0-attempt-1", "photo-1-attempt-1", "photo-1-attempt-2"])
        self.assertCountEqual(starts, [0, 1, 1])
        self.assertCountEqual([receipt for receipt, _ in transfers], receipts)
        bodies = dict(transfers)
        self.assertNotEqual(bodies["photo-0-attempt-1"], bodies["photo-1-attempt-1"])
        self.assertEqual(bodies["photo-1-attempt-2"], bodies["photo-1-attempt-1"])

    def test_reselecting_after_reload_skips_a_photo_that_reached_drive(self):
        hashes = []

        def start(route):
            body = route.request.post_data_json
            hashes.append((body["original_sha256"], body["sha256"]))
            route.fulfill(json=SESSION if len(hashes) == 1 else {**VERIFIED, "duplicate": True})

        self.page.route("/api/uploads/start", start)
        confirmations = []
        transfers = self.track_transfers()

        def interrupt(route):
            confirmations.append(route.request.post_data_json["receipt"])
            route.abort()

        self.page.route("/api/uploads/complete", interrupt)
        self.page.goto(EVENT_LINK)
        self.page.locator("#files").set_input_files(PHOTO)
        self.skip_retry_delays()
        self.upload.click()
        expect(self.photos_heading).to_have_text("1 photo failed")
        self.assertEqual(self.page.evaluate("window.retryDelays"), [1000, 2000])
        self.assertEqual(transfers, ["PUT"])
        self.assertEqual(confirmations, ["pending"] * 3)
        self.page.reload()
        expect(self.page.locator(".file-row")).to_have_count(0)
        self.page.locator("#files").set_input_files(PHOTO)
        self.upload.click()
        expect(self.photos_heading).to_have_text("1 duplicate skipped")
        self.assertEqual(len(hashes), 2)
        self.assertEqual(hashes[0], hashes[1])
        self.assertEqual(transfers, ["PUT"])
