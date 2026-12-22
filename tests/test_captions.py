import unittest
from unittest.mock import patch

from upload_helpers import ROOT, IndexTestCase

from src.hub import google, http
from src.hub.photos import captions, drive
from src.hub.photos.caption_language import filename_label


class CaptionLanguageTests(unittest.TestCase):
    def test_short_british_filename_labels(self):
        for text, expected in [
            ("Playing soccer outdoors.", "playing-football-outdoors"),
            ("Children building stick shelters", "young-people-building-stick-shelters"),
            ("../Trees / & tents", "trees-tents"),
            ("Four people outdoors", None),
            ("4 people outdoors", None),
            ("Climbing", None),
            ("Too many words in this sentence", None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(filename_label(text), expected)


class CaptionTests(IndexTestCase):
    def setUp(self):
        super().setUp()
        self.env.CLOUDFLARE_ACCOUNT_ID = "a" * 32
        self.env.CLOUDFLARE_AI_TOKEN = "token"
        self.db.execute(
            """INSERT INTO photos (root_id, file_id, sha256, upload_album_id, upload_token, uploader_email, verified_at)
               VALUES (?, 'file', 'abc', ?, 'token', 'leader@example.org', unixepoch())""",
            (ROOT, ROOT),
        )
        self.db.execute(
            "INSERT INTO caption_jobs (root_id, file_id, sha256, name) VALUES (?, 'file', 'abc', 'Camp_001.jpg')",
            (ROOT,),
        )
        self.file = {
            "id": "file",
            "name": "Camp_001.jpg",
            "sha256Checksum": "abc",
            "parents": [ROOT],
            "thumbnailLink": "https://lh3.googleusercontent.com/example",
        }
        self.drive = self.enterContext(patch.object(drive, "request_json", return_value=self.file))
        self.enterContext(patch.object(google, "access_token", return_value="drive-token"))
        self.enterContext(patch.object(captions, "image_payload", return_value="{}"))
        self.http = self.enterContext(patch.object(http, "request"))
        self.thumbnail = http.HttpResponse(200, b"\xff\xd8\xffpreview")
        self.http.side_effect = [
            self.thumbnail,
            http.HttpResponse(200, b'{"success":true,"result":{"response":"Playing soccer"}}'),
        ]

    def job(self):
        return self.db.execute(
            "SELECT failures, due_at > unixepoch() AS delayed FROM caption_jobs"
        ).fetchone()

    async def test_rename_uses_authenticated_thumbnail_and_finishes_once(self):
        renamed = {"id": "file", "name": "Camp_001_playing-football.jpg"}
        self.drive.side_effect = [self.file, self.file, renamed]
        await captions.run_one(self.request)
        self.assertIsNone(self.job())
        self.assertEqual(
            self.http.await_args_list[0].kwargs["headers"], {"Authorization": "Bearer drive-token"}
        )
        self.assertEqual(self.drive.await_args_list[-1].args[2:], ("PATCH", {"name": renamed["name"]}))

    async def test_manual_changes_before_or_during_captioning_win(self):
        for changes in [
            {"name": "Edited.jpg"},
            {"parents": ["other"]},
            {"sha256Checksum": "changed"},
            {"trashed": True},
        ]:
            with self.subTest(changes=changes):
                self.drive.return_value = {**self.file, **changes}
                await captions.rename(
                    self.request, {"file_id": "file", "sha256": "abc", "album": ROOT, "name": "Camp_001.jpg"}
                )
        self.http.assert_not_awaited()
        self.drive.side_effect = [self.file, {**self.file, "name": "Edited.jpg"}]
        await captions.run_one(self.request)
        self.assertIsNone(self.job())

    async def test_lost_rename_response_does_not_append_a_second_caption(self):
        self.drive.side_effect = [
            self.file,
            self.file,
            OSError(),
            {**self.file, "name": "Camp_001_playing-football.jpg"},
        ]
        await captions.run_one(self.request)
        self.assertTrue(self.job()["delayed"])
        self.db.execute("UPDATE caption_jobs SET due_at = 0")
        await captions.run_one(self.request)
        self.assertIsNone(self.job())

    async def test_claimed_job_cannot_be_picked_up_by_another_run(self):
        async def overlapping_run(request, job):
            await captions.run_one(request)

        with patch.object(captions, "rename", side_effect=overlapping_run) as rename:
            await captions.run_one(self.request)
            rename.assert_awaited_once()
        self.assertIsNone(self.job())

    async def test_missing_thumbnail_is_retried_but_eventually_skipped(self):
        del self.file["thumbnailLink"]
        await captions.run_one(self.request)
        self.assertEqual(tuple(self.job()), (1, 1))
        await captions.run_one(self.request)
        self.drive.assert_awaited_once()
        for _ in range(captions.MAX_ATTEMPTS - 1):
            self.db.execute("UPDATE caption_jobs SET due_at = 0")
            await captions.run_one(self.request)
        self.assertIsNone(self.job())
        self.http.assert_not_awaited()

    async def test_untrusted_thumbnail_never_receives_drive_token(self):
        self.file["thumbnailLink"] = "https://lh3.googleusercontent.com.example.org/photo"
        await captions.run_one(self.request)
        self.http.assert_not_awaited()

    async def test_temporary_capacity_delays_only_the_job_but_daily_quota_pauses_the_archive(self):
        self.http.side_effect = [
            self.thumbnail,
            http.HttpResponse(429, b'{"errors":[{"code":3040}]}'),
            self.thumbnail,
            http.HttpResponse(429, b'{"errors":[{"code":3036}]}'),
        ]
        await captions.run_one(self.request)
        self.assertEqual(tuple(self.job()), (1, 1))
        self.db.execute("UPDATE caption_jobs SET due_at = 0")
        await captions.run_one(self.request)
        self.assertEqual(self.http.await_count, 4)
        self.db.execute("UPDATE caption_jobs SET due_at = 0")
        await captions.run_one(self.request)
        self.assertEqual(self.http.await_count, 4)
        self.assertEqual(self.job()["failures"], 1)
