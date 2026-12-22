from pathlib import Path

from browser import BrowserTestCase
from playwright.sync_api import expect

EVENT = {
    "id": "a&b",
    "title": "Camp",
    "startsAt": "2024-06-30T23:30:00Z",
    "endsAt": "2024-07-03T12:00:00Z",
    "sections": ["Cubs"],
}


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
        self.page.route("/api/config", lambda r: r.fulfill(json=self.config))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [EVENT]}))

    def test_event_year_is_normalised_for_requests(self):
        self.page.clock.install(time="2025-01-01T12:00:00Z")
        self.page.goto("/photos/")
        year = self.page.locator("#event-year")
        year.fill("02024")
        with self.page.expect_request("**/api/events?year=2024"):
            year.press("Tab")

    def test_skip_link_bypasses_photo_navigation(self):
        self.page.goto("/photos/")
        expect(self.page.get_by_role("heading", name="Upload photos")).to_be_visible()
        self.page.keyboard.press("Tab")
        self.page.keyboard.press("Enter")
        self.page.keyboard.press("Tab")
        expect(self.page.get_by_role("radio", name="Existing event")).to_be_focused()

    def test_missing_event_name_stays_flagged_until_corrected(self):
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": []}))
        self.page.goto("/photos/")
        self.page.locator("#choose-new").check()
        name = self.page.locator("#album-name")
        name.press("Tab")
        error = self.page.locator("#album-error")
        expect(error).to_contain_text("Enter an event name")
        self.page.get_by_label("Cubs", exact=True).check()
        self.page.locator("#album-date").fill("2025-06-02")
        expect(error).to_contain_text("Enter an event name")
        expect(name).to_have_attribute("aria-invalid", "true")
        expect(name).to_have_attribute("aria-errormessage", "album-error")
        name.fill("Camp")
        expect(name).to_have_attribute("aria-invalid", "false")
        expect(error).to_be_empty()

    def test_event_filters_use_london_dates(self):
        self.page.goto("/photos/")
        self.page.locator("#search").fill("cubs")
        self.page.locator("#event-month").select_option("07")
        expect(self.page.locator(".event-info")).to_contain_text("1 \u2013 3 Jul")
        self.page.locator("#event-month").select_option("06")
        expect(self.page.locator(".event")).to_be_hidden()

    def test_change_clears_the_event_warning_and_keeps_filters(self):
        self.page.clock.install(time="2024-06-01T12:00:00Z")
        self.page.goto("/photos/")
        search = self.page.locator("#search")
        search.fill("camp")
        month = self.page.locator("#event-month")
        month.select_option("07")
        self.page.locator(".event").click()
        warning = self.page.locator("#event-warning")
        expect(warning).to_contain_text("1 July 2024")
        self.page.get_by_role("button", name="Change").click()
        expect(warning).to_be_empty()
        expect(search).to_be_focused()
        expect(search).to_have_value("camp")
        expect(month).to_have_value("07")
        self.page.clock.set_system_time("2024-07-01T12:00:00Z")
        self.page.locator(".event").click()
        expect(warning).to_be_empty()

    def test_saved_event_can_be_filtered_and_reselected(self):
        saved = {
            "existing": "ticket",
            "title": "Hill walk",
            "startsAt": "2024-06-01T00:00:00+01:00",
            "sections": ["Scouts"],
        }
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [EVENT, saved]}))
        self.page.goto("/photos/")
        walk = self.page.get_by_role("button", name="1 Jun Hill walk Scouts")
        self.page.locator("#search").fill("scouts")
        walk.click()
        expect(self.page.locator("#destination-title")).to_have_text("Hill walk")
        expect(self.page.locator("#destination-details")).to_contain_text("1 Jun 2024")
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.locator("#search")).to_have_value("scouts")
        self.page.locator("#event-month").select_option("07")
        expect(self.page.locator("#events")).to_be_hidden()
        expect(self.page.locator("#events-status")).to_have_text("No events found.")
        self.page.locator("#event-month").select_option("06")
        walk.click()
        expect(self.page.locator("#destination-summary")).to_be_visible()

    def test_change_refreshes_expired_drive_choices_but_reuses_recent_results(self):
        self.page.clock.install(time="2024-07-01T12:00:00Z")
        saved = {"existing": "first", "title": "Walk", "startsAt": "2024-06-01T00:00:00Z", "sections": []}
        refreshed = {**saved, "existing": "second", "title": "Hill walk"}
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [refreshed]}))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [saved]}), times=1)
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
        saved = {"existing": "first", "title": "Walk", "startsAt": "2024-06-01T00:00:00Z", "sections": []}
        refreshed = {**saved, "existing": "second", "title": "Hill walk"}
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [refreshed]}))
        self.page.route("**/api/events?*", lambda r: r.fulfill(json={"events": [saved]}), times=1)
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [refreshed]}))
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": [saved]}), times=1)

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
        self.page.locator("#album-date").fill("2024-06-01")
        check_refresh("#matching-events", "#album-name")

    def test_year_only_matches_offer_existing_and_separate_events(self):
        match = {
            "existing": "ticket",
            "title": "Picnic",
            "sections": ["Cubs"],
            "year": 1996,
        }
        self.page.route("**/api/album-matches?year=1996", lambda r: r.fulfill(json={"matches": [match]}))
        self.page.goto("/photos/")
        self.page.get_by_role("radio", name="New event").check()
        self.page.get_by_label("I only know the year").check()
        self.page.get_by_role("combobox", name="Year").select_option("1996")
        self.page.get_by_label("Cubs", exact=True).check()
        panel = self.page.locator("#album-matches")
        expect(panel).to_contain_text("Picnic")
        expect(panel).to_contain_text("Is this your event?")
        separate = panel.get_by_role("button", name="Create a separate event")
        expect(separate).to_be_disabled()
        self.page.locator("#album-name").fill("1996-06-01 Summer camp")
        expect(self.page.locator("#album-error")).to_contain_text("Leave the date out")
        expect(separate).to_be_disabled()
        self.page.locator("#album-name").fill("Summer camp")
        separate.click()
        expect(self.page.locator("#destination-title")).to_have_text("Summer camp")
        expect(self.page.locator("#destination-details")).to_contain_text("1996")
        self.page.get_by_role("button", name="Change").click()
        self.page.locator("#album-name").clear()
        picnic = panel.get_by_role("button", name="Picnic")
        picnic.focus()
        expect(self.page.locator("#album-error")).to_be_empty()
        picnic.press("Enter")
        expect(self.page.get_by_role("button", name="Change")).to_have_accessible_description(
            "Picnic Cubs · 1996"
        )
        expect(self.page.locator("#destination-details")).to_contain_text("1996")
        self.page.get_by_role("button", name="Change").click()
        expect(self.page.locator("#album-error")).to_be_empty()
        expect(self.page.get_by_role("combobox", name="Year")).to_have_value("1996")
        self.page.get_by_label("Cubs", exact=True).uncheck()
        expect(panel).to_be_hidden()

    def test_back_keeps_a_dated_event_in_date_mode(self):
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": []}))
        self.page.goto("/photos/")
        self.page.get_by_role("radio", name="New event").check()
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
        self.page.goto("/photos/")
        self.page.get_by_role("radio", name="New event").check()
        self.page.get_by_label("I only know the year").press("Space")
        self.page.keyboard.press("Tab")
        expect(self.page.get_by_role("combobox", name="Year")).to_be_focused()

    def test_new_album_filters_sections_and_reuses_recent_matches(self):
        calls = []

        def matches(route):
            calls.append(route.request.url)
            route.fulfill(
                json={
                    "matches": [
                        {
                            "existing": "ticket",
                            "title": "Camp",
                            "sections": ["Cubs"],
                            "startsAt": "1996-05-31T00:00:00+01:00",
                            "year": 1996,
                        },
                        {
                            "id": "walk",
                            "title": "Walk",
                            "startsAt": "1996-06-01T12:00:00Z",
                            "sections": ["Scouts"],
                            "year": 1996,
                        },
                    ],
                }
            )

        self.page.route("**/api/album-matches?*", matches)
        self.page.goto("/photos/")
        self.page.get_by_text("New event", exact=True).click()
        self.page.locator("#album-name").fill("Woodland walk")
        cubs = self.page.get_by_label("Cubs", exact=True)
        cubs.check()
        self.page.locator("#album-date").fill("1996-06-01")
        camp = self.page.locator("#matching-events button").filter(has_text="Camp")
        expect(camp.locator(".event-date span")).to_have_text("31")
        camp.click()
        expect(self.page.locator("#destination-details")).to_contain_text("31 May 1996")
        back = self.page.locator("#change-destination")
        expect(back).to_be_focused()
        back.click()
        expect(self.page.locator("#album-name")).to_be_focused()
        self.page.get_by_label("Whole Group", exact=True).check()
        expect(cubs).not_to_be_checked()
        expect(self.page.locator("#matching-events button")).to_have_count(2)
        self.page.get_by_role("button", name="Create a separate event").click()
        expect(self.page.locator("#destination-title")).to_have_text("Woodland walk")
        back.click()
        self.page.locator("#matching-events").get_by_text("Walk").click()
        expect(back).to_be_focused()
        self.assertEqual(len(calls), 1)

    def test_browsing_months_waits_for_a_date_before_searching(self):
        self.page.route("**/api/album-matches?*", lambda r: r.fulfill(json={"matches": []}))
        self.page.goto("/photos/")
        self.page.get_by_role("radio", name="New event").check()
        self.page.get_by_label("Cubs", exact=True).check()
        date = self.page.get_by_label("Start date", exact=True)
        date.focus()
        date.evaluate("input => input.showPicker()")
        self.page.keyboard.press("PageUp")
        self.page.keyboard.press("PageUp")
        expect(self.page.locator("#album-date:open")).to_be_visible()
        with self.page.expect_request("**/api/album-matches?day=*"):
            self.page.keyboard.press("Enter")

    def test_older_album_search_cannot_replace_the_current_result(self):
        requests = []
        self.page.route("**/api/album-matches?*", lambda route: requests.append(route))
        self.page.goto("/photos/")
        self.page.get_by_text("New event", exact=True).click()
        self.page.get_by_label("Cubs", exact=True).check()
        for day in ["2024-07-01", "2024-07-02"]:
            with self.page.expect_request("**/api/album-matches?*"):
                self.page.locator("#album-date").fill(day)
        self.page.wait_for_function("document.getElementById('album-date').value === '2024-07-02'")
        match = {
            "title": "Latest",
            "startsAt": "2024-07-02T12:00:00Z",
            "id": "event",
            "sections": [],
            "year": 2024,
        }
        requests[1].fulfill(json={"matches": [match]})
        panel = self.page.locator("#album-matches")
        expect(panel).to_contain_text("Latest")
        with self.page.expect_event("requestfinished", predicate=lambda req: "2024-07-01" in req.url):
            requests[0].fulfill(json={"matches": []})
        expect(panel).to_contain_text("Latest")

    def test_failed_lookup_leaves_new_album_available(self):
        for status, message in [(401, "Sign-in expired"), (503, "Please try again later")]:
            with self.subTest(status=status):
                self.page.route(
                    "**/api/album-matches?*",
                    lambda r, *, code=status: r.fulfill(status=code, json={}),
                    times=1,
                )
                self.page.goto("/photos/")
                self.page.get_by_text("New event", exact=True).click()
                self.page.locator("#album-name").fill("Camp")
                self.page.get_by_label("Cubs", exact=True).check()
                self.page.locator("#album-date").fill("2024-05-01")
                expect(self.page.locator("#match-status")).to_contain_text(message)
                expect(self.page.locator("#album-name")).to_be_editable()

    def test_startup_retry_reopens_the_picker(self):
        self.page.route("/api/config", lambda route: route.fulfill(status=503), times=1)
        self.page.goto("/photos/")
        self.page.get_by_role("alert").get_by_role("link", name="Try again").click()
        expect(self.page.get_by_role("searchbox")).to_be_visible()

    def test_sign_out_can_be_retried_on_mobile(self):
        self.page.set_viewport_size({"width": 375, "height": 667})
        requests = []
        self.page.route("/api/auth/logout", requests.append)
        self.page.goto("/photos/")
        button = self.page.get_by_role("button", name="Sign out")
        with self.page.expect_request("/api/auth/logout"):
            button.click()
        expect(button).to_be_disabled()
        requests[0].fulfill(status=503)
        error = self.page.get_by_role("alert").filter(has_text="Sign-out failed")
        expect(error).to_be_in_viewport()
        expect(button).to_be_enabled()
        with self.page.expect_request("/api/auth/logout"):
            button.click()
        requests[1].fulfill(json={"signed_out": True})
        expect(self.page).to_have_url("https://hub.test/")

    def test_event_errors_never_show_html_or_json_parser_messages(self):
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
