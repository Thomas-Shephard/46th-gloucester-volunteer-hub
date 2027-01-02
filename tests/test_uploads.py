import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import ANY, call, patch

import jwt
from fastapi import HTTPException
from helpers import CONFIG, sign_in
from upload_helpers import ROOT, UploadTestCase

from src.hub.group import group
from src.hub.photos import drive, uploads
from src.hub.photos.routes import NewAlbum, event_destination, filename_prefix, sanitise_folder_name
from src.hub.scoutworks import Event, Section


class AlbumDestinationTests(unittest.TestCase):
    def setUp(self):
        self.event = Event(
            id="camp",
            title="Camp",
            startsAt=datetime(2026, 6, 30, 23, 30, tzinfo=UTC),
            endsAt=None,
            sections=[],
        )

    def test_configured_sections_work_together(self):
        sections = group.album_sections
        self.assertNotIn("Whole Group", sections)
        album = NewAlbum(name="Camp", sections=list(reversed(sections)), year=group.founding_year)
        self.assertEqual(album.sections, list(sections))
        self.assertLessEqual(len(b"sections") + len(drive.SECTIONS.dump_json(album.sections)), 124)

    def test_event_without_sections_defaults_to_whole_group(self):
        self.assertEqual(event_destination(self.event).sections, ["Whole Group"])

    def test_folder_truncation_removes_trailing_full_stop(self):
        self.assertEqual(sanitise_folder_name("A" * 119 + ".extra"), "A" * 119)

    def test_filename_falls_back_when_title_has_no_words(self):
        self.assertEqual(filename_prefix(date(2026, 7, 1), "\U0001f389"), "2026-07-01_Untitled")

    def test_scoutworks_section_names_are_preserved(self):
        self.event.sections = [Section(name="Cubs/Scouts"), Section(name="Cubs-Scouts")]
        self.assertEqual(event_destination(self.event).sections, ["Cubs-Scouts", "Cubs/Scouts"])

    def test_event_sections_are_unique_and_in_group_order(self):
        self.event.sections = [Section(name=name) for name in ("Scouts", "Cubs", "Scouts")]
        with patch.object(group, "album_sections", ("Cubs", "Scouts")):
            album = event_destination(self.event)
        self.assertEqual(album.sections, ["Cubs", "Scouts"])


class UploadBatchTests(UploadTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(group, "album_sections", ("Cubs", "Scouts", "Music")))
        self.create_folder = self.enterContext(
            patch.object(drive, "get_or_create_album", return_value="drive-folder")
        )
        self.album = {"name": "Woodland walk", "sections": ["Cubs"], "year": 2024}

    def post_batch(self, *, count=1, event_year=None, **destination):
        url = "/api/uploads/batch"
        if event_year is not None:
            url += f"?event_year={event_year}"
        return self.client.post(url, json={"count": count, **destination})

    def batch_claims(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        claims = jwt.decode(response.json()["album"], CONFIG.session_secret, algorithms=["HS256"])
        self.assertEqual(claims["kind"], "album")
        return claims

    def test_uploads_open_at_the_event_start(self):
        start = datetime(2026, 7, 1, 12, tzinfo=UTC)
        camp = Event(id="camp", title="Camp", startsAt=start, endsAt=start + timedelta(days=2), sections=[])
        with (
            patch("src.hub.photos.routes.datetime") as clock,
            patch("src.hub.scoutworks.events_for", return_value=[camp]),
        ):
            clock.now.return_value = start - timedelta(seconds=1)
            response = self.post_batch(event_id="camp", event_year=2026)
            self.assertEqual(response.status_code, 422)
            self.assertIn("hasn't started", response.json()["detail"])
            self.create_folder.assert_not_awaited()

            for now in (start, start + timedelta(seconds=1)):
                with self.subTest(now=now):
                    clock.now.return_value = now
                    self.assertEqual(self.post_batch(event_id="camp", event_year=2026).status_code, 200)

    def test_batch_requires_exactly_one_destination(self):
        for destination in [
            {},
            {"existing": ""},
            {"event_id": "camp", "existing": "folder"},
            {"event_id": "camp", "album": self.album},
            {"album": self.album, "existing": "folder"},
        ]:
            with self.subTest(destination=destination):
                self.assertEqual(self.post_batch(event_year=2026, **destination).status_code, 422)
        self.create_folder.assert_not_awaited()

    def test_existing_albums_use_the_current_drive_folder_and_filename_prefix(self):
        folders = {
            "manual:hike": drive.EventFolder("dated", ["Cubs"], date(2024, 7, 1), "Hike"),
            "manual:picnic": drive.EventFolder("old", ["Cubs"], None, "Group picnic"),
        }
        with (
            patch.object(drive, "event_folders", return_value=folders),
            patch("src.hub.scoutworks.events_for", return_value=[]) as scoutworks,
        ):
            (historical,) = self.client.get("/api/album-matches?year=2024").json()["matches"]
            self.assertEqual(historical["title"], "Group picnic")
            scoutworks.assert_not_awaited()
            browsed, undated = self.client.get("/api/events?year=2024").json()["events"]
            self.assertEqual(undated["year"], 2024)
            self.assertIsNone(undated["startsAt"])
            (suggested,) = self.client.get("/api/album-matches?day=2024-07-01").json()["matches"]

            folders["manual:hike"] = folders["manual:hike"]._replace(title="Hill walk")
            for source, choice, folder, prefix in [
                ("year", historical, "old", "2024_Group-picnic"),
                ("browse year only", undated, "old", "2024_Group-picnic"),
                ("browse", browsed, "dated", "2024-07-01_Hill-walk"),
                ("day", suggested, "dated", "2024-07-01_Hill-walk"),
            ]:
                with self.subTest(source=source):
                    claims = self.batch_claims(
                        self.post_batch(existing=choice["existing"], event_year=choice["year"])
                    )
                    self.assertEqual(claims["prefix"], prefix)
                    self.assertEqual(claims["folder"], folder)
                    self.assertEqual(choice["folder_url"], drive.FOLDER_URL + folder)
                    self.create_folder.assert_not_awaited()

    def test_saved_album_remains_available_after_event_is_unpublished(self):
        folders = {"live:camp": drive.EventFolder("camp-folder", ["Cubs"], date(2024, 6, 1), "Camp")}
        hike = Event(id="hike", title="Hike", startsAt="2024-06-01T12:00:00Z", endsAt=None, sections=[])
        with (
            patch.object(drive, "event_folders", return_value=folders) as lookup,
            patch("src.hub.scoutworks.events_for", return_value=[hike]),
        ):
            claims = self.batch_claims(self.post_batch(existing="camp-folder", event_year=2024))
        lookup.assert_awaited_once_with(ANY, ROOT, 2024)
        self.assertEqual(claims["folder"], "camp-folder")
        self.assertEqual(claims["prefix"], "2024-06-01_Camp")

    def test_unavailable_albums_cannot_reserve_upload_numbers(self):
        folders = {
            "manual:future": drive.EventFolder("future", ["Cubs"], date(2024, 7, 2), "Walk"),
            "live:camp": drive.EventFolder("old", ["Cubs"], date(2024, 6, 1), "Camp"),
        }
        event = Event(id="camp", title="Camp", startsAt="2024-07-02T12:00:00Z", endsAt=None, sections=[])
        with (
            patch("src.hub.photos.routes.datetime") as clock,
            patch("src.hub.scoutworks.events_for", return_value=[event]),
            patch.object(drive, "event_folders", return_value=folders),
        ):
            clock.now.return_value = datetime(2024, 7, 1, tzinfo=UTC)
            for folder in ("missing", "future", "old"):
                with self.subTest(folder=folder):
                    response = self.post_batch(existing=folder, event_year=2024)
                    self.assertEqual(response.status_code, 409)
                    self.assertIn("Change", response.json()["detail"])
        self.assertIsNone(self.db.execute("SELECT next_number FROM counters").fetchone())

    def test_invalid_batch_sizes_are_rejected(self):
        for count in (0, 201, True, 1.5):
            with self.subTest(count=count):
                response = self.post_batch(album=self.album, count=count)
                self.assertEqual(response.status_code, 422)
        self.create_folder.assert_not_awaited()

    def test_maximum_batch_reserves_a_number_for_each_photo(self):
        batch = self.batch_claims(self.post_batch(album=self.album, count=200))
        self.assertEqual(batch["count"], 200)
        following = self.batch_claims(self.post_batch(album=self.album, count=2))
        self.assertEqual(following["first"], 201)
        self.assertEqual(uploads.upload_name(following, 1), "2024_Woodland-walk_202.jpg")

    def test_invalid_year_skips_scoutworks_and_drive(self):
        with (
            patch("src.hub.scoutworks.events_for") as events,
            patch.object(drive, "event_folders") as folders,
        ):
            for year in (None, 0):
                with self.subTest(year=year):
                    self.assertEqual(self.post_batch(event_id="camp", event_year=year).status_code, 422)
                    self.assertEqual(self.post_batch(existing="folder", event_year=year).status_code, 422)
            events.assert_not_awaited()
            folders.assert_not_awaited()

    def test_missing_event_does_not_create_an_album(self):
        walk = Event(id="walk", title="Walk", sections=[], startsAt="2026-01-02T10:00:00Z", endsAt=None)
        with patch("src.hub.scoutworks.events_for", return_value=[walk]):
            self.assertEqual(self.post_batch(event_id="missing", event_year=2026).status_code, 404)
        self.create_folder.assert_not_awaited()

    def test_event_batch_uses_stable_id_and_dated_filename(self):
        camp = Event(
            id="camp",
            title="Autumn / camp",
            startsAt="2026-10-15T23:30:00Z",
            endsAt="2026-10-17T23:30:00Z",
            sections=[{"id": "c", "name": "Cubs"}],
        )
        walk = camp.model_copy(update={"id": "walk", "title": "Walk"})
        with patch("src.hub.scoutworks.events_for", return_value=[walk, camp]):
            response = self.post_batch(event_id="camp", event_year=2026)
        data = self.batch_claims(response)
        album, key = self.create_folder.call_args.args[1:]
        self.assertEqual(key, "live:camp")
        self.assertEqual(album.year, 2026)
        self.assertEqual(album.end_date, date(2026, 10, 18))
        self.assertEqual(album.name, "2026-10-16 Autumn - camp (Cubs)")
        self.assertEqual(data["folder"], "drive-folder")
        self.assertEqual(uploads.upload_name(data, 0), "2026-10-16_Autumn-camp_001.jpg")

    def album_destination(self, **changes):
        response = self.post_batch(album={**self.album, **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return self.create_folder.call_args.args[1:]

    def test_album_accepts_the_founding_year(self):
        album, _ = self.album_destination(year=group.founding_year)
        self.assertEqual(album.year, group.founding_year)

    def test_album_date_changes_the_folder_identity_and_filename_prefix(self):
        undated = self.batch_claims(self.post_batch(album=self.album))
        album, key = self.create_folder.call_args.args[1:]
        self.assertEqual(album.name, "Woodland walk (Cubs)")
        self.assertEqual(undated["prefix"], "2024_Woodland-walk")

        dated = self.batch_claims(self.post_batch(album={**self.album, "date": "2024-06-01"}))
        dated_album, dated_key = self.create_folder.call_args.args[1:]
        self.assertEqual(dated_album.name, "2024-06-01 Woodland walk (Cubs)")
        self.assertEqual(dated["prefix"], "2024-06-01_Woodland-walk")
        self.assertNotEqual(key, dated_key)

        for end in (date(2024, 6, 1), date(2024, 6, 3)):
            with self.subTest(end=end):
                album, key = self.album_destination(date="2024-06-01", end_date=end.isoformat())
                self.assertEqual(album.name, dated_album.name)
                self.assertEqual(key, dated_key)
                self.assertEqual(album.end_date, end)

    def test_album_identity_ignores_whitespace_but_distinguishes_sections(self):
        _, key = self.album_destination()
        self.assertEqual(key, self.album_destination(name=" Woodland walk ")[1])
        self.assertNotEqual(key, self.album_destination(sections=["Scouts"])[1])

    def test_joint_albums_follow_group_order(self):
        album, key = self.album_destination(sections=["Scouts", "Cubs"])
        self.assertEqual(album.name, "Woodland walk (Cubs and Scouts)")
        self.assertEqual((album, key), self.album_destination(sections=["Cubs", "Scouts"]))
        album, _ = self.album_destination(sections=["Music", "Scouts", "Cubs"])
        self.assertEqual(album.name, "Woodland walk (Cubs, Scouts and Music)")

    @patch("src.hub.photos.routes.datetime")
    def test_invalid_album_details_are_rejected(self, clock):
        clock.now.return_value = datetime(2024, 7, 1, tzinfo=UTC)
        for changes in [
            {"sections": ["Whole Group", "Cubs"]},
            {"sections": ["Cubs", "Cubs"]},
            {"sections": ["Other"]},
            {"name": " "},
            {"sections": ["../Cubs"]},
            {"name": ".."},
            {"name": "Walk/run"},
            {"name": "2024-07-01 Walk"},
            {"date": "2023-06-01"},
            {"date": "2024-02-30"},
            {"end_date": "2024-06-02"},
            {"date": "2024-06-02", "end_date": "2024-06-01"},
            {"date": "2024-07-02"},
            {"year": 2025},
            {"year": group.founding_year - 1},
            {"sections": []},
        ]:
            with self.subTest(changes=changes):
                response = self.post_batch(album={**self.album, **changes})
                self.assertEqual(response.status_code, 422)
        self.create_folder.assert_not_awaited()


class AlbumLinkTests(UploadTestCase):
    url = "/api/album-links"

    def setUp(self):
        super().setUp()
        self.album = {"name": "Walk", "sections": ["Cubs", "Scouts"], "year": 2024, "date": None}
        self.batch = {"album": self.album, "count": 1}

    def share_link(self, album):
        response = self.client.post(self.url, json=album)
        self.assertEqual(response.status_code, 200, response.text)
        return f"{self.url}/{response.json()['id']}"

    def test_links_reuse_normalised_album_details(self):
        links = set()
        with patch.object(drive, "request_json") as remote:
            for day in (None, "2024-02-29"):
                with self.subTest(day=day):
                    album = {**self.album, "date": day}
                    unordered = {**album, "name": " Walk ", "sections": ["Scouts", "Cubs"]}
                    link = self.client.post(self.url, json=unordered).json()["id"]
                    links.add(link)
                    self.assertRegex(link, r"^[a-f0-9]{32}$")
                    self.assertEqual(self.client.post(self.url, json=album).json()["id"], link)
                    self.assertEqual(self.client.get(f"{self.url}/{link}").json(), album)
            remote.assert_not_called()
        self.assertEqual(len(links), 2)

    def test_shared_camp_can_end_next_year(self):
        today = datetime.now(UTC).date()
        album = {
            **self.album,
            "year": today.year,
            "date": today.isoformat(),
            "end_date": f"{today.year + 1}-01-02",
        }
        self.assertEqual(self.client.get(self.share_link(album)).json(), album)

    def test_shared_link_opens_the_folder_after_the_first_batch(self):
        url = self.share_link(self.album)
        with (
            patch.object(drive, "find_folder", return_value=None),
            patch.object(drive, "new_id", side_effect=["year", "walk"]),
            patch.object(drive, "create_folder"),
            patch.object(drive, "verify_folder"),
        ):
            result = self.client.post("/api/uploads/batch", json=self.batch).json()
        self.assertEqual(result["folder_url"], drive.FOLDER_URL + "walk")

        draft = {**self.album, "name": "Picnic"}
        draft_url = self.share_link(draft)
        with patch.object(drive, "request_json", return_value={"parents": [ROOT]}) as remote:
            self.assertEqual(self.client.get(draft_url).json(), draft)
            self.assertEqual(self.client.get(url).json(), {**self.album, "folder_url": result["folder_url"]})
            (lookup,) = remote.await_args_list
            self.assertEqual(lookup.args[1].partition("?")[0], "files/walk")
        with patch.object(drive, "request_json", return_value={"parents": [ROOT], "trashed": True}):
            self.assertEqual(self.client.get(url).json(), self.album)
        with patch.object(drive, "request_json", side_effect=HTTPException(502)):
            self.assertEqual(self.client.get(url).status_code, 502)

    def test_existing_folder_takes_precedence_over_a_shared_end_date(self):
        properties = {}

        def respond(request, path):
            if path.startswith("files/year?"):
                return {"parents": [ROOT]}
            folder = {"parents": ["year"]}
            if "appProperties" in path:
                folder["appProperties"] = properties
            return folder

        album = {**self.album, "date": "2024-06-01"}
        url = self.share_link({**album, "end_date": "2024-06-04"})
        with (
            patch.object(drive, "find_folder", return_value=None),
            patch.object(drive, "new_id", side_effect=["year", "camp"]),
            patch.object(drive, "create_folder"),
            patch.object(drive, "request_json", side_effect=respond),
        ):
            response = self.client.post("/api/uploads/batch", json={"count": 1, "album": album})
            self.assertEqual(response.status_code, 200, response.text)
            expected = {**album, "folder_url": drive.FOLDER_URL + "camp"}
            self.assertEqual(self.client.get(url).json(), expected)
            properties["endDate"] = "2024-06-03"
            self.assertEqual(self.client.get(url).json(), {**expected, "end_date": "2024-06-03"})

    def test_shared_link_continues_numbering_in_a_reserved_album(self):
        url = self.share_link(self.album)
        slot = "album:manual:e09a26d298feb643bbe74d786d8901ec10e2b89611be9a373c44c45e77dd6088"
        self.db.execute("INSERT INTO folders (root_id, slot, folder_id) VALUES (?, ?, 'walk')", (ROOT, slot))
        self.db.execute(
            "INSERT INTO counters (root_id, folder_id, next_number) VALUES (?, 'walk', 42)", (ROOT,)
        )
        with patch.object(drive, "verify_folder", return_value={}):
            self.assertEqual(self.client.get(url).json()["folder_url"], drive.FOLDER_URL + "walk")
            response = self.client.post("/api/uploads/batch", json=self.batch)
        self.assertEqual(response.json()["folder_url"], drive.FOLDER_URL + "walk")
        claims = jwt.decode(response.json()["album"], CONFIG.session_secret, algorithms=["HS256"])
        self.assertEqual(claims["first"], 42)

    def test_failed_folder_creation_keeps_the_shared_draft(self):
        url = self.share_link(self.album)
        with (
            patch.object(drive, "find_folder", side_effect=[None, "year"]),
            patch.object(drive, "new_id", return_value="walk"),
            patch.object(drive, "create_folder", side_effect=HTTPException(502)),
            patch.object(drive, "request_json") as remote,
        ):
            self.assertEqual(self.client.post("/api/uploads/batch", json=self.batch).status_code, 502)
            self.assertEqual(self.client.get(url).json(), self.album)
            remote.assert_not_called()

    def test_unavailable_and_invalid_albums(self):
        url = self.share_link(self.album)
        with patch.object(group, "album_sections", ("Cubs",)):
            self.assertEqual(self.client.get(url).status_code, 410)
        self.assertEqual(self.client.get(self.url + "/" + "0" * 32).status_code, 404)
        self.assertEqual(self.client.post(self.url, json={**self.album, "year": 2100}).status_code, 422)

    def test_link_only_opens_in_the_original_archive(self):
        url = self.share_link(self.album)
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = "other-archive"
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_removed_volunteer_cannot_create_a_link(self):
        sign_in(self.client, internal=False)
        with patch("src.hub.google.volunteer_member", return_value=False):
            self.assertEqual(self.client.post(self.url, json=self.album).status_code, 403)

    def test_sharing_and_opening_links_require_sign_in(self):
        url = self.share_link(self.album)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.post(self.url, json=self.album).status_code, 401)


class EventMatchingTests(UploadTestCase):
    def test_camp_matches_through_the_day_after_it_ends(self):
        camp = drive.EventFolder("folder", ["Cubs"], date(2024, 7, 28), "Camp", date(2024, 8, 4))
        with (
            patch("src.hub.scoutworks.events_for", return_value=[]),
            patch.object(drive, "event_folders", return_value={"manual:camp": camp}),
        ):
            (event,) = self.client.get("/api/events?year=2024").json()["events"]
            self.assertEqual(event["endsAt"], "2024-08-04T23:59:59.999999+01:00")
            for day in ("2024-08-01", "2024-08-03", "2024-08-04", "2024-08-05"):
                with self.subTest(day=day):
                    (match,) = self.client.get(f"/api/album-matches?day={day}").json()["matches"]
                    self.assertEqual(match["year"], 2024)
                    self.assertEqual(match["endsAt"], event["endsAt"])
            self.assertEqual(self.client.get("/api/album-matches?day=2024-08-06").json()["matches"], [])

    def test_nearby_matches_span_new_year_and_show_the_closest_first(self):
        camp = Event(
            id="camp",
            title="Camp",
            sections=[],
            startsAt="2023-12-28T10:00:00Z",
            endsAt="2024-01-01T12:00:00Z",
        )
        walk = Event(id="walk", title="Walk", sections=[], startsAt="2024-01-02T10:00:00Z", endsAt=None)
        old = camp.model_copy(update={"id": "old", "endsAt": None})
        trek = Event(
            id="trek",
            title="Trek",
            sections=[],
            startsAt="2023-12-29T10:00:00Z",
            endsAt="2023-12-31T12:00:00Z",
        )
        folders = {
            "manual:hike": drive.EventFolder("a", ["Cubs"], date(2023, 12, 31), "Hike"),
            "manual:trip": drive.EventFolder("b", ["Cubs"], date(2023, 12, 30), "Trip"),
        }
        picnic = drive.EventFolder("c", ["Cubs"], date(2024, 1, 1), "Picnic")
        with (
            patch("src.hub.scoutworks.events_for", side_effect=[[old, camp, trek], [camp, walk]]) as events,
            patch.object(drive, "event_folders", side_effect=[folders, {"manual:picnic": picnic}]) as albums,
        ):
            matches = self.client.get("/api/album-matches?day=2024-01-01").json()["matches"]
        self.assertEqual(events.await_args_list, [call(2023, ANY), call(2024, ANY)])
        self.assertEqual([request.args[2] for request in albums.await_args_list], [2023, 2024])
        self.assertEqual(matches[0]["title"], "Picnic")
        self.assertEqual(
            [(item["title"], item["year"]) for item in matches[1:-1]],
            [("Walk", 2024), ("Hike", 2023), ("Trek", 2023)],
        )
        self.assertEqual(matches[-1]["id"], "camp")
        self.assertEqual(matches[-1]["year"], 2023)

    def test_new_year_matches_reject_conflicting_folders_for_one_event(self):
        camp = Event(id="camp", title="Camp", sections=[], startsAt="2023-12-31T10:00:00Z", endsAt=None)
        folders = [
            {"live:camp": drive.EventFolder("first", ["Cubs"], date(2023, 12, 31), "Camp")},
            {"live:camp": drive.EventFolder("second", ["Cubs"], date(2024, 1, 1), "Camp")},
        ]
        with (
            patch("src.hub.scoutworks.events_for", side_effect=[[camp], []]),
            patch.object(drive, "event_folders", side_effect=folders),
        ):
            response = self.client.get("/api/album-matches?day=2024-01-01")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], drive.DUPLICATE_FOLDERS)

    def test_rescheduled_event_cannot_be_selected_through_its_old_folder(self):
        event = Event(id="camp", title="Camp", sections=[], startsAt="2024-07-02T10:00:00Z", endsAt=None)
        folders = {
            "live:camp": drive.EventFolder("old", ["Cubs"], date(2024, 7, 1), "Camp"),
            "manual:walk": drive.EventFolder("id", ["Cubs"], date(2024, 7, 2), "Walk"),
        }
        with (
            patch("src.hub.photos.routes.datetime", wraps=datetime) as clock,
            patch("src.hub.scoutworks.events_for", return_value=[event]),
            patch.object(drive, "event_folders", return_value=folders),
        ):
            clock.now.return_value = datetime(2024, 7, 1, tzinfo=UTC)
            (choice,) = self.client.get("/api/events?year=2024").json()["events"]
            self.assertEqual(choice["title"], event.title)
            self.assertEqual(datetime.fromisoformat(choice["startsAt"]), event.startsAt)
            self.assertIsNone(choice["endsAt"])
            self.assertEqual(self.client.get("/api/album-matches?day=2024-07-01").json(), {"matches": []})

    def test_browsing_and_matching_prefer_scoutworks_over_linked_albums(self):
        event = Event(
            id="camp",
            title="Camp",
            startsAt="2024-06-30T23:00:00Z",
            endsAt="2024-07-01T12:00:00+01:00",
            sections=[Section(name="Cubs")],
        )
        folders = {
            "live:camp": drive.EventFolder("linked", ["Scouts"], date(2024, 7, 1), "Old title"),
            "manual:hike": drive.EventFolder("folder", ["Cubs", "Scouts"], date(2024, 7, 2), "Hike"),
            "manual:picnic": drive.EventFolder("old", ["Cubs"], None, "Group picnic"),
        }
        camp = ("camp", "Camp", ["Cubs"], drive.FOLDER_URL + "linked")
        hike = (None, "Hike", ["Cubs", "Scouts"], drive.FOLDER_URL + "folder")
        picnic = (None, "Group picnic", ["Cubs"], drive.FOLDER_URL + "old")
        for url, field, expected in [
            ("/api/events?year=2024", "events", [hike, camp, picnic]),
            ("/api/album-matches?day=2024-07-01", "matches", [camp, hike]),
        ]:
            with (
                self.subTest(url=url),
                patch("src.hub.scoutworks.events_for", return_value=[event]),
                patch.object(drive, "event_folders", return_value=folders),
            ):
                choices = self.client.get(url).json()[field]
                self.assertEqual(choices[expected.index(camp)]["endsAt"], "2024-07-01T12:00:00+01:00")
                self.assertEqual(
                    [
                        (item.get("id"), item["title"], item["sections"], item["folder_url"])
                        for item in choices
                    ],
                    expected,
                )
