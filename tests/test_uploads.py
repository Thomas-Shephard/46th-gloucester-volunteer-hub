import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from helpers import CONFIG, ENV, hub_client, sign_in
from upload_helpers import UploadTestCase

from src.hub import auth
from src.hub.config import LOCAL
from src.hub.group import group
from src.hub.photos import drive, uploads
from src.hub.photos.routes import NewAlbum, event_destination, sanitise_folder_name, section_folder
from src.hub.scoutworks import Event, Section


class AlbumSectionTests(unittest.TestCase):
    def test_configured_sections_work_together(self):
        sections = group.album_sections
        self.assertNotIn("Whole Group", sections)
        for name in sections:
            with self.subTest(name=name):
                self.assertEqual(sanitise_folder_name(name), name)
        album = NewAlbum(name="Camp", sections=list(reversed(sections)), year=group.founding_year)
        self.assertEqual(album.sections, list(sections))
        self.assertLessEqual(len(section_folder(album.sections)), 120)


class EventDestinationTests(unittest.TestCase):
    def setUp(self):
        self.event = Event(
            id="camp",
            title="Camp",
            startsAt=datetime(2026, 6, 30, 23, 30, tzinfo=UTC),
            endsAt=None,
            sections=[],
        )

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


class UploadBatchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(group, "founding_year", 1980))
        self.enterContext(patch.object(group, "album_sections", ("Cubs", "Scouts", "Music")))
        self.client = hub_client(SimpleNamespace(**ENV), headers={"Origin": LOCAL})
        sign_in(self.client)
        self.enterContext(patch("src.hub.photos.uploads.enabled", return_value=True))
        self.prepare = self.enterContext(patch("src.hub.photos.upload_index.prepare_batch"))
        self.create_folder = self.enterContext(
            patch("src.hub.photos.drive.get_or_create_album", return_value="folder")
        )
        self.enterContext(patch("src.hub.photos.upload_index.reserve_numbers", return_value=1))
        self.photo = {"name": "camp.HEIC", "size": 4096}
        self.album = {"name": "Woodland walk", "sections": ["Cubs"], "year": 2024}

    def post_batch(self, *, photos=None, event_year=None, **destination):
        url = "/api/uploads/batch"
        if event_year is not None:
            url += f"?event_year={event_year}"
        return self.client.post(
            url, json={"photos": [self.photo] if photos is None else photos, **destination}
        )

    def test_uploads_open_at_the_event_start(self):
        now = datetime(2026, 7, 1, 12, tzinfo=UTC)
        with (
            patch("src.hub.photos.routes.datetime") as clock,
            patch("src.hub.scoutworks.events_for") as events,
        ):
            clock.now.return_value = now
            for offset, expected in [(1, 422), (0, 200), (-1, 200)]:
                with self.subTest(offset=offset):
                    events.return_value = [
                        Event(
                            id="camp",
                            title="Camp",
                            startsAt=now + timedelta(seconds=offset),
                            endsAt=now + timedelta(days=2),
                            sections=[],
                        )
                    ]
                    self.create_folder.reset_mock()
                    response = self.post_batch(event_id="camp", event_year=2026)
                    self.assertEqual(response.status_code, expected)
                    if offset > 0:
                        self.assertIn("hasn't started", response.json()["detail"])
                        self.create_folder.assert_not_awaited()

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
        self.prepare.assert_not_awaited()
        self.create_folder.assert_not_awaited()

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

    def test_batch_accepts_the_maximum_count_and_size(self):
        photos = [{"name": f"{i}.jpg", "size": 25 * 1024 * 1024} for i in range(200)]
        response = self.post_batch(album=self.album, photos=photos)
        self.assertEqual(response.status_code, 200, response.text)

    def test_invalid_year_skips_scoutworks(self):
        with patch("src.hub.scoutworks.events_for") as events:
            for year in (None, 0):
                with self.subTest(year=year):
                    self.assertEqual(self.post_batch(event_id="camp", event_year=year).status_code, 422)
            events.assert_not_awaited()

    def test_missing_event_does_not_create_an_album(self):
        with patch("src.hub.scoutworks.events_for", return_value=[]):
            self.assertEqual(self.post_batch(event_id="missing", event_year=2026).status_code, 404)
        self.prepare.assert_not_awaited()
        self.create_folder.assert_not_awaited()

    def album_destination(self, **changes):
        response = self.post_batch(album={**self.album, **changes})
        self.assertEqual(response.status_code, 200, response.text)
        return self.create_folder.call_args.args[1:]

    def test_album_accepts_the_founding_year(self):
        path, _ = self.album_destination(year=group.founding_year)
        self.assertEqual(path[0], str(group.founding_year))

    def test_album_date_changes_the_folder_and_identity(self):
        path, key = self.album_destination()
        self.assertEqual(path, ["2024", "Cubs", "Woodland walk"])
        dated, dated_key = self.album_destination(date="2024-06-01")
        self.assertEqual(dated[-1], "2024-06-01 Woodland walk")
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

    def test_invalid_album_details_are_rejected(self):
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
            {"year": 2100},
            {"year": group.founding_year - 1},
            {"sections": []},
        ]:
            with self.subTest(changes=changes):
                response = self.post_batch(album={**self.album, **changes})
                self.assertEqual(response.status_code, 422)
        self.prepare.assert_not_awaited()
        self.create_folder.assert_not_awaited()

    def test_event_batch_uses_stable_id_and_dated_filename(self):
        camp = Event(
            id="camp",
            title="Autumn camp",
            startsAt="2026-10-16T17:00:00Z",
            endsAt=None,
            sections=[{"id": "c", "name": "Cubs"}],
        )
        with patch("src.hub.scoutworks.events_for", return_value=[camp]):
            response = self.post_batch(event_id="camp", event_year=2026)
        self.assertEqual(response.status_code, 200)
        path, key = self.create_folder.call_args.args[1:]
        self.assertEqual(key, "live:camp")
        self.assertEqual(path, ["2026", "Cubs", "2026-10-16 Autumn camp"])
        data = auth.verify_token(response.json()["album"], CONFIG, "album")
        assert data is not None
        self.assertEqual(
            uploads.upload_name(data, 0, "roasting campfire marshmallows"),
            "2026-10-16_Autumn-camp_001_roasting-campfire-marshmallows.jpg",
        )

    def test_named_album_filename_uses_known_date_or_year(self):
        for day, stamp in [(None, "2024"), ("2024-06-01", "2024-06-01")]:
            with self.subTest(day=day):
                response = self.post_batch(album={**self.album, "date": day})
                self.assertEqual(response.status_code, 200)
                data = auth.verify_token(response.json()["album"], CONFIG, "album")
                assert data is not None
                self.assertEqual(uploads.upload_name(data, 0, ""), f"{stamp}_Woodland-walk_001.jpg")


class AlbumLinkTests(UploadTestCase):
    url = "/api/album-links"

    def setUp(self):
        super().setUp()
        self.album = {"name": "Walk", "sections": ["Cubs", "Scouts"], "year": 2024, "date": None}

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

    def test_unavailable_and_invalid_albums(self):
        link = self.client.post(self.url, json=self.album).json()["id"]
        with patch.object(group, "album_sections", ("Cubs",)):
            self.assertEqual(self.client.get(f"{self.url}/{link}").status_code, 410)
        self.assertEqual(self.client.get(self.url + "/" + "0" * 32).status_code, 404)
        self.assertEqual(self.client.post(self.url, json={**self.album, "year": 2100}).status_code, 422)

    def test_sharing_and_opening_links_require_sign_in(self):
        link = self.client.post(self.url, json=self.album).json()["id"]
        self.client.cookies.clear()
        self.assertEqual(self.client.get(f"{self.url}/{link}").status_code, 401)
        self.assertEqual(self.client.post(self.url, json=self.album).status_code, 401)

    def test_nearby_matches_include_spanning_events_and_cross_new_year(self):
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
            "manual:hike": drive.EventFolder("a", "Cubs", datetime(2023, 12, 31).date(), "Hike"),
            "manual:trip": drive.EventFolder("b", "Cubs", datetime(2023, 12, 30).date(), "Trip"),
        }
        with (
            patch("src.hub.scoutworks.events_for", side_effect=[[old, camp], [camp, walk]]),
            patch.object(drive, "event_folders", side_effect=[folders, {}]),
        ):
            matches = self.client.get("/api/album-matches?day=2024-01-01").json()["matches"]
        self.assertCountEqual([item["title"] for item in matches], ["Hike", "Camp", "Walk"])

    def test_future_drive_album_is_unavailable_for_browsing_and_matching(self):
        tomorrow = datetime(2024, 7, 2).date()
        day = tomorrow - timedelta(days=1)
        with (
            patch("src.hub.photos.routes.datetime", wraps=datetime) as clock,
            patch("src.hub.scoutworks.events_for", return_value=[]),
            patch.object(
                drive,
                "event_folders",
                return_value={"manual:walk": drive.EventFolder("id", "Cubs", tomorrow, "Walk")},
            ),
        ):
            clock.now.return_value = datetime.combine(day, datetime.min.time(), UTC)
            self.assertEqual(self.client.get(f"/api/events?year={day.year}").json(), {"events": []})
            self.assertEqual(self.client.get(f"/api/album-matches?day={day}").json(), {"matches": []})

    def test_suggested_album_reuses_signed_folder_and_deduplicates_events(self):
        event = Event(
            id="camp",
            title="Camp",
            startsAt="2024-06-30T23:30:00Z",
            endsAt=None,
            sections=[Section(name="Cubs")],
        )
        folders = [
            {
                "id": "linked",
                "name": "2024-07-01 Camp",
                "parents": ["section"],
                "appProperties": {"album": "live:camp"},
            },
            {
                "id": "folder",
                "name": "2024-07-01 Hike",
                "parents": ["section"],
                "appProperties": {"album": "manual:abc"},
            },
        ]
        folders.append(
            {
                "id": "old",
                "name": "Group picnic",
                "parents": ["section"],
                "appProperties": {"album": "manual:picnic"},
            }
        )
        pages = [
            {"files": [{"id": "year"}]},
            {"files": [{"id": "section", "name": "Cubs and Scouts"}]},
            {"files": folders},
        ]
        with (
            patch("src.hub.scoutworks.events_for", return_value=[event]) as scoutworks,
            patch("src.hub.photos.drive.request_json", side_effect=pages * 3),
        ):
            choices = self.client.get("/api/events?year=2024").json()["events"]
            self.assertEqual([item["title"] for item in choices], ["Camp", "Hike"])
            self.assertEqual(choices[0]["sections"], ["Cubs"])
            self.assertEqual(choices[1]["sections"], ["Cubs", "Scouts"])
            result = self.client.get("/api/album-matches?day=2024-07-01").json()
            scoutworks.reset_mock()
            historical = self.client.get("/api/album-matches?year=2024").json()["matches"]
            scoutworks.assert_not_awaited()
            self.assertEqual([item["title"] for item in historical], ["Group picnic"])
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual(result["matches"][0]["id"], "camp")
        self.assertEqual(result["matches"][0]["sections"], ["Cubs"])
        match = result["matches"][1]
        self.assertEqual(match["title"], "Hike")
        self.assertEqual(match["sections"], ["Cubs", "Scouts"])
        body = {"existing": choices[1]["existing"], "photos": [{"name": "a.jpg", "size": 10}]}
        with (
            patch("src.hub.photos.drive.get_or_create_album") as create,
            patch("src.hub.photos.drive.verify_folder", return_value={}),
        ):
            upload = self.client.post("/api/uploads/batch", json=body).json()
            claims = auth.verify_token(upload["album"], CONFIG, "album")
            assert claims is not None
            self.assertEqual(claims["prefix"], "2024-07-01_Hike")
            self.assertEqual(claims["folder"], "folder")
            self.assertEqual(
                self.client.post("/api/uploads/batch", json={**body, "existing": "folder"}).status_code, 403
            )
            self.assertEqual(self.db.execute("SELECT next_number FROM counters").fetchone()[0], 2)
            create.assert_not_awaited()
