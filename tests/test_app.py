import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from helpers import ENV, hub_client, sign_in

from src.hub.config import LOCAL
from src.hub.group import group
from src.hub.scoutworks import Event
from src.hub.uploads import NewAlbum, event_destination, sanitise_folder_name, section_folder


class AlbumSectionTests(unittest.TestCase):
    def test_configured_sections_work_together(self):
        sections = group.album_sections
        self.assertEqual(len(sections), len(set(sections)))
        self.assertNotIn("Whole Group", sections)
        for name in sections:
            self.assertEqual(sanitise_folder_name(name), name)
        album = NewAlbum(name="Camp", sections=list(reversed(sections)), year=group.founding_year)
        self.assertEqual(album.sections, list(sections))
        self.assertLessEqual(len(section_folder(album.sections)), 120)


class UploadBatchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(group, "founding_year", 1980))
        self.enterContext(patch.object(group, "album_sections", ("Cubs", "Scouts", "Music")))
        self.client = hub_client(SimpleNamespace(**ENV), headers={"Origin": LOCAL})
        sign_in(self.client)
        self.enterContext(patch("src.hub.drive.enabled", return_value=True))
        self.prepare = self.enterContext(patch("src.hub.upload_index.prepare_batch"))
        self.album = self.enterContext(patch("src.hub.drive.get_or_create_album", return_value="folder"))
        self.enterContext(patch("src.hub.upload_index.reserve_numbers", return_value=1))
        self.photo = {"name": "camp.HEIC", "size": 4096}

    def test_future_event_blocked_before_drive_folder_creation(self):
        now = datetime(2026, 7, 1, 12, tzinfo=UTC)
        for offset, expected in [(1, 422), (0, 200), (-1, 200)]:
            event = Event(
                id="timed",
                title="Camp",
                startsAt=now + timedelta(seconds=offset),
                endsAt=now + timedelta(days=2),
                sections=[],
            )
            with (
                self.subTest(offset=offset),
                patch("src.hub.uploads.datetime") as clock,
                patch("src.hub.scoutworks.events_for", return_value=[event]),
            ):
                clock.now.return_value = now
                body = {"event_id": "timed", "photos": [self.photo]}
                response = self.client.post("/api/uploads/batch?event_year=2026", json=body)
                self.assertEqual(response.status_code, expected)
                if offset > 0:
                    self.assertIn("hasn't started", response.json()["detail"])
                    self.album.assert_not_awaited()

    def test_invalid_batches(self):
        for changes in [{}, {"existing": ""}, {"event_id": "camp", "existing": "folder"}]:
            with self.subTest(changes=changes):
                self.assertEqual(
                    self.client.post(
                        "/api/uploads/batch", json={"photos": [self.photo], **changes}
                    ).status_code,
                    422,
                )
        for photo in [
            {"name": "../camp.jpg", "size": 1},
            {"name": "..jpg", "size": 1},
            {"name": "notes.svg", "size": 1},
            {"name": "photo.jpg", "size": 0},
            {"name": "photo.jpg", "size": 25 * 1024 * 1024 + 1},
        ]:
            self.assertEqual(
                self.client.post(
                    "/api/uploads/batch?event_year=2026", json={"event_id": "camp", "photos": [photo]}
                ).status_code,
                422,
            )
        for photos in [[], [self.photo] * 201]:
            self.assertEqual(
                self.client.post(
                    "/api/uploads/batch?event_year=2026", json={"event_id": "camp", "photos": photos}
                ).status_code,
                422,
            )
        with patch("src.hub.scoutworks.events_for", return_value=[]) as events:
            batch = {"event_id": "missing", "photos": [self.photo]}
            for query in ["", "?event_year=0"]:
                self.assertEqual(self.client.post("/api/uploads/batch" + query, json=batch).status_code, 422)
            events.assert_not_awaited()
            self.assertEqual(
                self.client.post("/api/uploads/batch?event_year=2026", json=batch).status_code, 404
            )
        self.album.assert_not_awaited()
        self.prepare.assert_not_awaited()

    def test_batch_accepts_the_maximum_count_and_size(self):
        album = {"name": "Camp", "sections": ["Cubs"], "year": 2024}
        photos = [{"name": f"{i}.jpg", "size": 25 * 1024 * 1024} for i in range(200)]
        response = self.client.post("/api/uploads/batch", json={"album": album, "photos": photos})
        self.assertEqual(response.status_code, 200, response.text)

    def test_folder_uses_london_date_and_safe_names(self):
        event = Event(
            id="stable",
            title="Walk / climb",
            startsAt="2026-06-30T23:30:00Z",
            endsAt=None,
            sections=[{"id": "one", "name": "Cubs"}, {"id": "two", "name": "Scouts"}],
        )
        path, prefix = event_destination(event)
        self.assertEqual(prefix, "2026-07-01_Walk---climb")
        self.assertEqual(path, ["Photos", "2026", "Cubs and Scouts", "2026-07-01 Walk - climb"])
        event.title = "A" * 119 + ".extra"
        path, _ = event_destination(event)
        self.assertEqual(path[-1], "2026-07-01 " + "A" * 119)
        event.title = "\U0001f389"
        _, prefix = event_destination(event)
        self.assertEqual(prefix, "2026-07-01_Untitled")
        event.sections.reverse()
        event.sections.append(event.sections[0])
        path, _ = event_destination(event)
        self.assertEqual(path[2], "Cubs and Scouts")
        event.sections = []
        path, _ = event_destination(event)
        self.assertEqual(path[2], "Whole Group")

    def test_named_album_dates_identity_and_validation(self):
        album = {"name": "Woodland walk", "sections": ["Cubs"], "year": 2024}

        def create(value):
            response = self.client.post("/api/uploads/batch", json={"album": value, "photos": [self.photo]})
            self.assertEqual(response.status_code, 200, response.text)
            return self.album.call_args.args[1:]

        create({**album, "year": group.founding_year})
        path, key = create(album)
        self.assertEqual(path, ["2024", "Cubs", "Woodland walk"])
        self.assertEqual(key, create({**album, "name": " Woodland walk "})[1])
        dated, dated_key = create({**album, "date": "2024-06-01"})
        self.assertEqual(dated[-1], "2024-06-01 Woodland walk")
        self.assertNotEqual(key, dated_key)
        self.assertNotEqual(key, create({**album, "sections": ["Scouts"]})[1])
        joint, joint_key = create({**album, "sections": ["Scouts", "Cubs"]})
        self.assertEqual(joint[1], "Cubs and Scouts")
        self.assertEqual(joint_key, create({**album, "sections": ["Cubs", "Scouts"]})[1])
        all_sections, _ = create({**album, "sections": ["Music", "Scouts", "Cubs"]})
        self.assertEqual(all_sections[1], "Cubs, Scouts and Music")
        self.album.reset_mock()
        for changes in [
            {"sections": ["Whole Group", "Cubs"]},
            {"sections": ["Cubs", "Cubs"]},
            {"sections": ["Other"]},
            {"name": " "},
            {"sections": ["../Cubs"]},
            {"name": ".."},
            {"name": "Walk/run"},
            {"date": "2023-06-01"},
            {"date": "2024-02-30"},
            {"year": 2100},
            {"year": group.founding_year - 1},
            {"sections": []},
        ]:
            with self.subTest(changes=changes):
                self.assertEqual(
                    self.client.post(
                        "/api/uploads/batch", json={"album": {**album, **changes}, "photos": [self.photo]}
                    ).status_code,
                    422,
                )
        self.assertEqual(
            self.client.post(
                "/api/uploads/batch", json={"event_id": "camp", "album": album, "photos": [self.photo]}
            ).status_code,
            422,
        )
        self.album.assert_not_awaited()
