import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import ANY, call, patch

from fastapi import HTTPException
from helpers import CONFIG, sign_in
from upload_helpers import ROOT, UploadTestCase

from src.hub import auth
from src.hub.group import group
from src.hub.photos import drive, uploads
from src.hub.photos.routes import NewAlbum, event_destination, sanitise_folder_name, section_folder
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
        for name in sections:
            with self.subTest(name=name):
                self.assertEqual(sanitise_folder_name(name), name)
        album = NewAlbum(name="Camp", sections=list(reversed(sections)), year=group.founding_year)
        self.assertEqual(album.sections, list(sections))
        self.assertLessEqual(len(section_folder(album.sections)), 120)

    def test_london_date_is_used_for_folder_and_filename(self):
        path, prefix = event_destination(self.event)
        self.assertEqual(path, ["Photos", "2026", "Whole Group", "2026-07-01 Camp"])
        self.assertEqual(prefix, "2026-07-01_Camp")

    def test_folder_and_filename_handle_punctuation(self):
        self.event.title = "Walk / climb"
        path, prefix = event_destination(self.event)
        self.assertEqual(path[-1], "2026-07-01 Walk - climb")
        self.assertEqual(prefix, "2026-07-01_Walk-climb")

    def test_folder_truncation_removes_trailing_full_stop(self):
        self.assertEqual(sanitise_folder_name("A" * 119 + ".extra"), "A" * 119)

    def test_filename_falls_back_when_title_has_no_words(self):
        self.event.title = "\U0001f389"
        _, prefix = event_destination(self.event)
        self.assertEqual(prefix, "2026-07-01_Untitled")

    def test_event_sections_are_unique_and_in_group_order(self):
        self.event.sections = [Section(name=name) for name in ("Scouts", "Cubs", "Scouts")]
        with patch.object(group, "album_sections", ("Cubs", "Scouts")):
            path, _ = event_destination(self.event)
        self.assertEqual(path[2], "Cubs and Scouts")


class UploadBatchTests(UploadTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(group, "album_sections", ("Cubs", "Scouts", "Music")))
        self.create_folder = self.enterContext(
            patch.object(drive, "get_or_create_album", return_value="drive-folder")
        )
        self.photo = {"name": "camp.HEIC", "size": 4096}
        self.album = {"name": "Woodland walk", "sections": ["Cubs"], "year": 2024}

    def post_batch(self, *, photos=None, event_year=None, **destination):
        url = "/api/uploads/batch"
        if event_year is not None:
            url += f"?event_year={event_year}"
        return self.client.post(
            url, json={"photos": [self.photo] if photos is None else photos, **destination}
        )

    def batch_claims(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        claims = auth.verify_token(response.json()["album"], CONFIG, "album")
        assert claims is not None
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

    def test_existing_album_tickets_reuse_the_verified_folder_and_filename_prefix(self):
        folders = {
            "manual:hike": drive.EventFolder("dated", "Cubs", date(2024, 7, 1), "Hike"),
            "manual:picnic": drive.EventFolder("old", "Cubs", None, "Group picnic"),
        }
        with (
            patch.object(drive, "event_folders", return_value=folders),
            patch("src.hub.scoutworks.events_for", return_value=[]) as scoutworks,
        ):
            (historical,) = self.client.get("/api/album-matches?year=2024").json()["matches"]
            self.assertEqual(historical["title"], "Group picnic")
            scoutworks.assert_not_awaited()
            (browsed,) = self.client.get("/api/events?year=2024").json()["events"]
            (suggested,) = self.client.get("/api/album-matches?day=2024-07-01").json()["matches"]

        for source, choice, folder, prefix in [
            ("year", historical, "old", "2024_Group-picnic"),
            ("browse", browsed, "dated", "2024-07-01_Hike"),
            ("day", suggested, "dated", "2024-07-01_Hike"),
        ]:
            with self.subTest(source=source), patch.object(drive, "verify_folder") as verify:
                claims = self.batch_claims(self.post_batch(existing=choice["existing"]))
                self.assertEqual(claims["prefix"], prefix)
                self.assertEqual(claims["folder"], folder)
                self.assertEqual(choice["folder_url"], drive.FOLDER_URL + folder)
                verify.assert_awaited_once_with(ANY, folder)
                self.create_folder.assert_not_awaited()

    def test_raw_folder_id_cannot_reserve_upload_numbers(self):
        invalid = self.post_batch(existing="folder")
        self.assertEqual(invalid.status_code, 403)
        self.assertIn("Change", invalid.json()["detail"])
        self.assertIsNone(self.db.execute("SELECT next_number FROM counters").fetchone())

    def test_invalid_photos_are_rejected(self):
        for photo in [
            {"name": "../camp.jpg", "size": 1},
            {"name": "..jpg", "size": 1},
            {"name": "notes.svg", "size": 1},
            {"name": "camp.webp", "size": 1},
            {"name": "photo.jpg", "size": 0},
            {"name": "photo.jpg", "size": 25 * 1024 * 1024 + 1},
        ]:
            with self.subTest(photo=photo):
                self.assertEqual(self.post_batch(album=self.album, photos=[photo]).status_code, 422)
        self.create_folder.assert_not_awaited()

    def test_invalid_batch_sizes_are_rejected(self):
        for count in (0, 201):
            with self.subTest(count=count):
                response = self.post_batch(album=self.album, photos=[self.photo] * count)
                self.assertEqual(response.status_code, 422)
        self.create_folder.assert_not_awaited()

    def test_maximum_batch_reserves_a_number_for_each_photo(self):
        photos = [{"name": f"{i}.jpg", "size": 25 * 1024 * 1024} for i in range(200)]
        batch = self.batch_claims(self.post_batch(album=self.album, photos=photos))
        self.assertEqual(batch["count"], 200)
        following = self.batch_claims(self.post_batch(album=self.album))
        self.assertEqual(following["first"], 201)

    def test_invalid_year_skips_scoutworks(self):
        with patch("src.hub.scoutworks.events_for") as events:
            for year in (None, 0):
                with self.subTest(year=year):
                    self.assertEqual(self.post_batch(event_id="camp", event_year=year).status_code, 422)
            events.assert_not_awaited()

    def test_missing_event_does_not_create_an_album(self):
        walk = Event(id="walk", title="Walk", sections=[], startsAt="2026-01-02T10:00:00Z", endsAt=None)
        with patch("src.hub.scoutworks.events_for", return_value=[walk]):
            self.assertEqual(self.post_batch(event_id="missing", event_year=2026).status_code, 404)
        self.create_folder.assert_not_awaited()

    def test_event_batch_uses_stable_id_and_dated_filename(self):
        camp = Event(
            id="camp",
            title="Autumn camp",
            startsAt="2026-10-16T17:00:00Z",
            endsAt=None,
            sections=[{"id": "c", "name": "Cubs"}],
        )
        walk = camp.model_copy(update={"id": "walk", "title": "Walk"})
        with patch("src.hub.scoutworks.events_for", return_value=[walk, camp]):
            response = self.post_batch(event_id="camp", event_year=2026)
        data = self.batch_claims(response)
        path, key = self.create_folder.call_args.args[1:]
        self.assertEqual(key, "live:camp")
        self.assertEqual(path, ["2026", "Cubs", "2026-10-16 Autumn camp"])
        self.assertEqual(data["folder"], "drive-folder")
        self.assertEqual(
            uploads.upload_name(data, 0, "roasting campfire marshmallows"),
            "2026-10-16_Autumn-camp_001_roasting-campfire-marshmallows.jpg",
        )

    def album_destination(self, **changes):
        response = self.post_batch(album={**self.album, **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return self.create_folder.call_args.args[1:]

    def test_album_accepts_the_founding_year(self):
        path, _ = self.album_destination(year=group.founding_year)
        self.assertEqual(path[0], str(group.founding_year))

    def test_album_date_changes_the_folder_identity_and_filename_prefix(self):
        undated = self.batch_claims(self.post_batch(album=self.album))
        path, key = self.create_folder.call_args.args[1:]
        self.assertEqual(path, ["2024", "Cubs", "Woodland walk"])
        self.assertEqual(undated["prefix"], "2024_Woodland-walk")

        dated = self.batch_claims(self.post_batch(album={**self.album, "date": "2024-06-01"}))
        dated_path, dated_key = self.create_folder.call_args.args[1:]
        self.assertEqual(dated_path[-1], "2024-06-01 Woodland walk")
        self.assertEqual(dated["prefix"], "2024-06-01_Woodland-walk")
        self.assertNotEqual(key, dated_key)

    def test_album_identity_ignores_whitespace_but_distinguishes_sections(self):
        _, key = self.album_destination()
        self.assertEqual(key, self.album_destination(name=" Woodland walk ")[1])
        self.assertNotEqual(key, self.album_destination(sections=["Scouts"])[1])

    def test_joint_albums_follow_group_order(self):
        path, key = self.album_destination(sections=["Scouts", "Cubs"])
        self.assertEqual(path[1], "Cubs and Scouts")
        self.assertEqual((path, key), self.album_destination(sections=["Cubs", "Scouts"]))
        path, _ = self.album_destination(sections=["Music", "Scouts", "Cubs"])
        self.assertEqual(path[1], "Cubs, Scouts and Music")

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
        self.batch = {"album": self.album, "photos": [{"name": "walk.jpg", "size": 100}]}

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

    def test_shared_link_opens_the_folder_after_the_first_batch(self):
        url = self.share_link(self.album)
        with (
            patch.object(drive, "find_folder", return_value=None),
            patch.object(drive, "new_id", side_effect=["year", "section", "walk"]),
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

    def test_failed_folder_creation_keeps_the_shared_draft(self):
        url = self.share_link(self.album)
        with (
            patch.object(drive, "find_folder", side_effect=[None, "year", "section"]),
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
        folders = {
            "manual:hike": drive.EventFolder("a", "Cubs", date(2023, 12, 31), "Hike"),
            "manual:trip": drive.EventFolder("b", "Cubs", date(2023, 12, 30), "Trip"),
        }
        picnic = drive.EventFolder("c", "Cubs", date(2024, 1, 1), "Picnic")
        with (
            patch("src.hub.scoutworks.events_for", side_effect=[[old, camp], [camp, walk]]) as events,
            patch.object(drive, "event_folders", side_effect=[folders, {"manual:picnic": picnic}]) as albums,
        ):
            matches = self.client.get("/api/album-matches?day=2024-01-01").json()["matches"]
        self.assertEqual(events.await_args_list, [call(2023, ANY), call(2024, ANY)])
        self.assertEqual([request.args[2] for request in albums.await_args_list], [2023, 2024])
        self.assertEqual(matches[0]["title"], "Picnic")
        self.assertEqual(
            [(item["title"], item["year"]) for item in matches[1:-1]],
            [("Walk", 2024), ("Hike", 2023)],
        )
        self.assertEqual(matches[-1]["id"], "camp")
        self.assertEqual(matches[-1]["year"], 2023)

    def test_new_year_matches_reject_conflicting_folders_for_one_event(self):
        camp = Event(id="camp", title="Camp", sections=[], startsAt="2023-12-31T10:00:00Z", endsAt=None)
        folders = [
            {"live:camp": drive.EventFolder("first", "Cubs", date(2023, 12, 31), "Camp")},
            {"live:camp": drive.EventFolder("second", "Cubs", date(2024, 1, 1), "Camp")},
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
            "live:camp": drive.EventFolder("old", "Cubs", date(2024, 7, 1), "Camp"),
            "manual:walk": drive.EventFolder("id", "Cubs", date(2024, 7, 2), "Walk"),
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
            "live:camp": drive.EventFolder("linked", "Scouts", date(2024, 7, 1), "Old title"),
            "manual:hike": drive.EventFolder("folder", "Cubs and Scouts", date(2024, 7, 2), "Hike"),
            "manual:picnic": drive.EventFolder("old", "Cubs", None, "Group picnic"),
        }
        camp = ("camp", "Camp", ["Cubs"], drive.FOLDER_URL + "linked")
        hike = (None, "Hike", ["Cubs", "Scouts"], drive.FOLDER_URL + "folder")
        for url, field, expected in [
            ("/api/events?year=2024", "events", [hike, camp]),
            ("/api/album-matches?day=2024-07-01", "matches", [camp, hike]),
        ]:
            with (
                self.subTest(url=url),
                patch("src.hub.scoutworks.events_for", return_value=[event]),
                patch.object(drive, "event_folders", return_value=folders),
            ):
                choices = self.client.get(url).json()[field]
                self.assertEqual(
                    [item["endsAt"] for item in choices if "endsAt" in item], ["2024-07-01T12:00:00+01:00"]
                )
                self.assertEqual(
                    [
                        (item.get("id"), item["title"], item["sections"], item["folder_url"])
                        for item in choices
                    ],
                    expected,
                )
