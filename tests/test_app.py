import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from test_auth import CONFIG, sign_in

from src import auth, group
from src.app import Event, app, event_destination


class UploadBatchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("src.group.FOUNDING_YEAR", 1980))
        self.enterContext(patch("src.group.ALBUM_SECTIONS", ("Cubs", "Scouts", "Music")))
        self.enterContext(patch.dict("os.environ", CONFIG))
        self.client = TestClient(app, base_url=auth.LOCAL, headers={"Origin": auth.LOCAL})
        sign_in(self.client)
        self.enterContext(patch("src.drive.enabled", return_value=True))
        self.enterContext(patch("src.drive.idx.require_index"))
        self.album = self.enterContext(patch("src.drive.album", return_value="folder"))
        self.enterContext(patch("src.drive.reserve_numbers", return_value=1))
        self.photo = {"name": "camp.HEIC", "size": 4096}

    def test_future_event_blocked_before_drive_folder_creation(self):
        now = datetime(2026, 7, 1, 12, tzinfo=timezone.utc)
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
                patch("src.app.datetime") as clock,
                patch("src.app.events_for", return_value=[event]),
            ):
                clock.now.return_value = now
                body = {"event_id": "timed", "photos": [self.photo]}
                response = self.client.post("/api/uploads/batch?event_year=2026", json=body)
                self.assertEqual(response.status_code, expected)
                if offset > 0:
                    self.assertIn("hasn't started", response.json()["detail"])
                    self.album.assert_not_awaited()

    def test_invalid_batches(self):
        for changes in [{}, {"year": 2100}, {"event_id": "camp", "existing": "folder"}]:
            with self.subTest(changes=changes):
                self.assertEqual(
                    self.client.post(
                        "/api/uploads/batch", json={"photos": [self.photo], **changes}
                    ).status_code,
                    422,
                )
        for photo in [
            {"name": "../camp.jpg", "size": 1},
            {"name": "notes.svg", "size": 1},
            {"name": "photo.jpg", "size": 0},
            {"name": "photo.jpg", "size": 50 * 1024 * 1024 + 1},
        ]:
            self.assertEqual(
                self.client.post(
                    "/api/uploads/batch?event_year=2026", json={"event_id": "camp", "photos": [photo]}
                ).status_code,
                422,
            )
        for photos in [[], [self.photo] * 501]:
            self.assertEqual(
                self.client.post(
                    "/api/uploads/batch?event_year=2026", json={"event_id": "camp", "photos": photos}
                ).status_code,
                422,
            )
        with patch("src.app.events_for", return_value=[]) as events:
            batch = {"event_id": "missing", "photos": [self.photo]}
            for query in ["", "?event_year=0"]:
                self.assertEqual(self.client.post("/api/uploads/batch" + query, json=batch).status_code, 422)
            events.assert_not_awaited()
            self.assertEqual(
                self.client.post("/api/uploads/batch?event_year=2026", json=batch).status_code, 404
            )
        self.album.assert_not_awaited()

    def test_folder_uses_london_date_and_safe_names(self):
        event = Event(
            id="stable",
            title="Walk / climb",
            startsAt="2026-06-30T23:30:00Z",
            sections=[{"id": "one", "name": "Cubs"}, {"id": "two", "name": "Scouts"}],
        )
        self.assertEqual(
            event_destination(event), ["Photos", "2026", "Cubs and Scouts", "2026-07-01 Walk - climb"]
        )
        event.sections.reverse()
        self.assertEqual(event_destination(event)[2], "Cubs and Scouts")
        event.sections = []
        self.assertEqual(event_destination(event)[2], "Whole Group")

    def test_named_album_dates_identity_and_validation(self):
        album = {"name": "Woodland walk", "section": "Cubs", "year": 2024}

        def create(value):
            response = self.client.post("/api/uploads/batch", json={"album": value, "photos": [self.photo]})
            self.assertEqual(response.status_code, 200, response.text)
            return self.album.call_args.args[1:]

        create({**album, "year": group.FOUNDING_YEAR})
        path, key = create(album)
        self.assertEqual(path, ["2024", "Cubs", "Woodland walk"])
        self.assertEqual(key, create({**album, "name": " Woodland walk "})[1])
        dated, dated_key = create({**album, "date": "2024-06-01"})
        self.assertEqual(dated[-1], "2024-06-01 Woodland walk")
        self.assertNotEqual(key, dated_key)
        self.assertNotEqual(key, create({**album, "section": "Scouts"})[1])
        joint, joint_key = create({**album, "section": "Scouts and Cubs"})
        self.assertEqual(joint[1], "Cubs and Scouts")
        self.assertEqual(joint_key, create({**album, "section": "Cubs and Scouts"})[1])
        all_sections, _ = create({**album, "section": "Music, Scouts and Cubs"})
        self.assertEqual(all_sections[1], "Cubs, Scouts and Music")
        self.album.reset_mock()
        for changes in [
            {"section": "Whole Group and Cubs"},
            {"section": "Cubs and Cubs"},
            {"section": "Other"},
            {"name": " "},
            {"section": "../Cubs"},
            {"name": ".."},
            {"date": "2023-06-01"},
            {"date": "2024-02-30"},
            {"year": 2100},
            {"year": group.FOUNDING_YEAR - 1},
            {"section": ""},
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
