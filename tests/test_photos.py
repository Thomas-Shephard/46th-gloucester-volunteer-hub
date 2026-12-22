from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from browser import BrowserTestCase
from playwright.sync_api import expect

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
            "album_sections": ["Cubs", "Scouts", "Whole Group"],
            "founding_year": 1953,
        }
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": []}))
        self.page.route("/api/config", lambda r: r.fulfill(json=self.config))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [EVENT]}))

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

    def test_shared_event_opens_the_summary_and_shares_the_same_link(self):
        other = {**EVENT, "id": "walk", "title": "Walk"}
        self.page.route("**/api/events?year=2024", lambda r: r.fulfill(json={"events": [other, EVENT]}))
        self.page.add_init_script("navigator.share = async ({url}) => window.shared = url")
        self.page.goto(EVENT_LINK + "&from=home#upload-heading")
        expect(self.page.get_by_role("heading", name="Camp")).to_be_visible()
        share = self.page.get_by_role("button", name="Share", exact=True)
        share.click()
        self.assertEqual(self.page.evaluate("window.shared"), "https://hub.test" + EVENT_LINK)
        self.page.get_by_role("button", name="Change").click()
        expect(self.page).to_have_url("https://hub.test/photos/?from=home#upload-heading")
        expect(share).to_be_hidden()
        expect(self.page.get_by_role("spinbutton", name="Year")).to_have_value("2024")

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

    def test_event_filters_use_london_dates(self):
        self.page.goto("/photos/")
        self.page.get_by_role("combobox", name="Month").select_option("07")
        expect(self.page.get_by_role("button", name="Camp")).to_contain_text("1 \u2013 3 Jul")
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
        expect(self.page.locator("#destination-details")).to_contain_text("1 Jun 2024")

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
        expect(self.page.locator("#destination-details")).to_contain_text("1 Jun 2024")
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

    def test_change_refreshes_expired_drive_choices_but_reuses_recent_results(self):
        self.page.clock.install(time="2024-07-01T12:00:00Z")
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [REFRESHED]}))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [SAVED]}), times=1)
        self.page.goto("/photos/")
        row = self.page.locator(".event")
        change = self.page.get_by_role("button", name="Change")
        row.click()
        change.click()
        row.click()
        expect(self.page.locator("#destination-title")).to_have_text("Walk")
        self.page.clock.fast_forward(61 * 60 * 1000)
        change.click()
        expect(row).to_contain_text("Hill walk")

    def test_idle_drive_choices_refresh_before_selection(self):
        self.page.clock.install(time="2024-07-01T12:00:00Z")
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [REFRESHED]}))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [SAVED]}), times=1)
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

        self.page.goto("/photos/")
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

    def test_jpeg_and_png_are_redrawn_upright_with_only_capture_times(self):
        self.page.goto("/")
        for ext in ("jpg", "png"):
            source = (Path(__file__).parent / "fixtures" / f"metadata.{ext}").read_bytes()
            with self.subTest(ext=ext):
                result = self.page.evaluate(
                    """async ([data, ext]) => {
                      const { preparePhoto } = await import("/photos/image.js");
                      const file = new File([Uint8Array.from(data)], "camp." + ext);
                      const jpeg = await preparePhoto(file);
                      const bitmap = await createImageBitmap(jpeg);
                      const ctx = new OffscreenCanvas(bitmap.width, bitmap.height).getContext("2d");
                      ctx.drawImage(bitmap, 0, 0);
                      const pixel = [...ctx.getImageData(40, 60, 1, 1).data];
                      return [jpeg.type, bitmap.width, bitmap.height, pixel, [...new Uint8Array(await jpeg.arrayBuffer())]];
                    }""",
                    [list(source), ext],
                )
                self.assertEqual(result[:3], ["image/jpeg", 80, 120])
                red, green, blue, _ = result[3]
                self.assertGreater(green, max(red, blue) + 80)
                jpeg = bytes(result[4])
                self.assertIn(b"2025:06:23 13:42:20", jpeg)
                self.assertIn(b"+01:00", jpeg)
                self.assertNotIn(b"PRIVATE", jpeg)
                self.assertNotIn(b"TEST", jpeg)
                self.assertNotIn(bytes.fromhex("88250004"), jpeg)
                self.assertNotIn(bytes.fromhex("01120003"), jpeg)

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
