import asyncio
import base64
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

from upload_helpers import ROOT, IndexTestCase

from src.hub import google, http
from src.hub.photos import captions, drive
from src.hub.photos.caption_language import filename_label


class CaptionLanguageTests(unittest.TestCase):
    def test_short_british_filename_labels(self):
        for text, expected in [
            ("Playing soccer outdoors.", "playing-football-outdoors"),
            ("Colorful tents", "colourful-tents"),
            ("Mixing paint colors", "mixing-paint-colours"),
            ("Kid climbing", "young-person-climbing"),
            ("Young girl canoeing", "young-person-canoeing"),
            ("Boys and girls hiking", "young-people-hiking"),
            ("Children building stick shelters", "young-people-building-stick-shelters"),
            ("../Trees / & tents", None),
            ("Sixty people hiking", None),
            ("Twenty-one walkers", None),
            ("Sorry, I cannot help", None),
            ("I can't tell", None),
            ("alex@example.org", None),
            ("https://example.org/camp", None),
            ("Label: hiking outdoors", None),
            ("Children playing in the playground", None),
            ("Four people outdoors", None),
            ("4 people outdoors", None),
            ("Climbing", None),
            ("Building wooden shelters in the forest", None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(filename_label(text), expected)


def ai_response(status, data):
    return SimpleNamespace(status=status, json=AsyncMock(return_value=data))


class CaptionTests(IndexTestCase):
    def setUp(self):
        super().setUp()
        self.env.AI = SimpleNamespace(
            run=AsyncMock(
                return_value=ai_response(200, {"choices": [{"message": {"content": "Playing soccer"}}]})
            )
        )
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
        thumbnail = http.HttpResponse(200, b"\xff\xd8\xffpreview")
        self.http = self.enterContext(patch.object(http, "request", return_value=thumbnail))

    def job(self):
        return self.db.execute(
            "SELECT failures, due_at > unixepoch() AS delayed FROM caption_jobs"
        ).fetchone()

    async def test_rename_uses_authenticated_thumbnail_and_finishes_once(self):
        self.db.execute("UPDATE photos SET upload_album_id = 'album'")
        self.file["parents"] = ["album"]
        album = {"parents": [ROOT]}
        renamed = {"id": "file", "name": "Camp_001_playing-football.jpg"}
        self.drive.side_effect = [self.file, album, album, self.file, renamed]
        await captions.run_one(self.request)
        self.assertIsNone(self.job())
        self.http.assert_awaited_once_with(
            self.file["thumbnailLink"], headers={"Authorization": "Bearer drive-token"}
        )
        self.env.AI.run.assert_awaited_once_with(ANY, ANY, {"returnRawResponse": True})
        content = self.env.AI.run.await_args_list[0].args[1]["messages"][0]["content"]
        image = next(part["image_url"]["url"] for part in content if part["type"] == "image_url")
        self.assertEqual(
            image, "data:image/jpeg;base64," + base64.b64encode(self.http.return_value.body).decode()
        )
        _, path, method, body = self.drive.await_args_list[-1].args
        self.assertEqual(path.partition("?")[0], "files/file")
        self.assertEqual((method, body), ("PATCH", {"name": renamed["name"]}))

    async def test_rejected_label_keeps_the_original_filename(self):
        self.env.AI.run.return_value = ai_response(
            200, {"choices": [{"message": {"content": "Four people hiking"}}]}
        )
        await captions.run_one(self.request)
        self.assertIsNone(self.job())
        self.drive.assert_awaited_once()

    async def test_album_outside_archive_never_fetches_a_thumbnail(self):
        self.db.execute("UPDATE photos SET upload_album_id = 'album'")
        self.file["parents"] = ["album"]
        for _ in range(captions.MAX_ATTEMPTS):
            self.db.execute("UPDATE caption_jobs SET due_at = 0")
            self.drive.side_effect = [self.file, {"parents": ["other-drive"]}, {"parents": []}]
            await captions.run_one(self.request)
        self.assertIsNone(self.job())
        self.http.assert_not_awaited()

    async def test_expired_claim_leaves_the_photo_for_a_later_run(self):
        with patch.object(captions, "time", return_value=float("inf")):
            await captions.run_one(self.request)
        self.assertIsNotNone(self.job())
        self.assertFalse(any("PATCH" in call.args for call in self.drive.await_args_list))

    async def test_changed_file_is_skipped_before_fetching_thumbnail(self):
        self.http.side_effect = AssertionError("Unexpected thumbnail download")
        job = {"file_id": "file", "sha256": "abc", "album": ROOT, "name": "Camp_001.jpg"}
        for changes in [
            {"id": "other"},
            {"name": "Edited.jpg"},
            {"parents": ["other"]},
            {"sha256Checksum": "changed"},
            {"trashed": True},
        ]:
            with self.subTest(changes=changes):
                self.drive.return_value = {**self.file, **changes}
                await captions.rename(self.request, job)

    async def test_rename_during_final_folder_check_wins(self):
        def verify_folder(request, album):
            if self.env.AI.run.await_count:
                self.drive.return_value = {**self.file, "name": "Edited.jpg"}

        with patch.object(drive, "verify_folder", side_effect=verify_folder):
            await captions.run_one(self.request)
        self.assertIsNone(self.job())
        self.env.AI.run.assert_awaited_once()
        self.assertFalse(any("PATCH" in call.args for call in self.drive.await_args_list))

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

    async def test_previous_worker_cannot_delete_or_refund_a_new_claim(self):
        self.enable_batches()

        def replace_claim(request, job):
            self.db.execute("UPDATE caption_jobs SET failures = 2, due_at = due_at + 600")
            if quota_exhausted:
                raise captions.DailyLimit

        for quota_exhausted in (False, True):
            with self.subTest(quota_exhausted=quota_exhausted):
                with patch.object(captions, "rename", side_effect=replace_claim):
                    self.db.execute("UPDATE caption_jobs SET failures = 0, due_at = 0")
                    await captions.run_one(self.request)
                job = self.job()
                self.assertIsNotNone(job)
                self.assertEqual(job["failures"], 2)

    async def test_missing_thumbnail_is_retried_but_eventually_skipped(self):
        self.drive.return_value = {**self.file, "thumbnailLink": None}
        await captions.run_one(self.request)
        self.assertEqual(tuple(self.job()), (1, 1))
        await captions.run_one(self.request)
        self.drive.assert_awaited_once()
        for _ in range(captions.MAX_ATTEMPTS - 1):
            self.db.execute("UPDATE caption_jobs SET due_at = 0")
            await captions.run_one(self.request)
        self.assertEqual(self.drive.await_count, 3)
        self.assertIsNone(self.job())
        self.http.assert_not_awaited()

    async def test_invalid_thumbnails_never_reach_ai(self):
        jpeg = self.http.return_value.body
        for response in (
            http.HttpResponse(503, jpeg),
            http.HttpResponse(200, b"not a JPEG"),
            http.HttpResponse(200, jpeg.ljust(150_001)),
        ):
            with self.subTest(status=response.status, size=len(response.body)):
                self.env.AI.run.reset_mock()
                self.http.return_value = response
                self.db.execute("UPDATE caption_jobs SET failures = 0, due_at = 0")
                await captions.run_one(self.request)
                self.env.AI.run.assert_not_awaited()
                self.assertTrue(self.job()["delayed"])

    async def test_untrusted_thumbnail_never_receives_drive_token(self):
        self.file["thumbnailLink"] = "https://lh3.googleusercontent.com.example.org/photo"
        await captions.run_one(self.request)
        self.http.assert_not_awaited()

    def enable_batches(self):
        def prepare(sql):
            return SimpleNamespace(bind=lambda *args: (sql, args))

        async def batch(statements):
            with self.db:
                self.db.execute("BEGIN")
                for sql, args in statements:
                    self.db.execute(sql, args)

        self.env.UPLOADS = SimpleNamespace(execute=self.db.execute, prepare=prepare, batch=batch)

    async def test_temporary_capacity_delays_only_the_job_but_daily_quota_pauses_the_archive(self):
        self.enable_batches()
        self.env.AI.run.side_effect = [
            ai_response(429, {"errors": [{"code": 3040}]}),
            ai_response(429, {"internalCode": 3036}),
        ]
        await captions.run_one(self.request)
        self.assertEqual(tuple(self.job()), (1, 1))
        self.db.execute("UPDATE caption_jobs SET due_at = 0")
        await captions.run_one(self.request)
        self.assertEqual(self.env.AI.run.await_count, 2)
        self.db.execute("UPDATE caption_jobs SET due_at = 0")
        await captions.run_one(self.request)
        self.assertEqual(self.env.AI.run.await_count, 2)
        self.assertEqual(self.job()["failures"], 1)

    async def test_daily_quota_preserves_the_last_attempt_for_tomorrow(self):
        self.enable_batches()
        self.db.execute("UPDATE caption_jobs SET failures = 2")
        self.env.AI.run.side_effect = [
            ai_response(429, {"errors": [{"code": "3036"}]}),
            self.env.AI.run.return_value,
        ]
        await captions.run_one(self.request)
        self.assertEqual(self.job()["failures"], 2)
        self.assertTrue(
            self.db.execute(
                "SELECT captions_paused_until = unixepoch('now', 'start of day', '+1 day') FROM indexed_roots"
            ).fetchone()[0]
        )

        self.db.execute("UPDATE indexed_roots SET captions_paused_until = 0")
        self.db.execute("UPDATE caption_jobs SET due_at = 0")
        renamed = {"id": "file", "name": "Camp_001_playing-football.jpg"}
        self.drive.side_effect = [self.file, self.file, renamed]
        await captions.run_one(self.request)
        self.assertEqual(self.drive.await_args_list[-1].args[2:], ("PATCH", {"name": renamed["name"]}))
        self.assertIsNone(self.job())

    async def test_interrupted_runs_cannot_retry_forever(self):
        with patch.object(captions, "rename", side_effect=asyncio.CancelledError):
            for _ in range(captions.MAX_ATTEMPTS):
                with self.assertRaises(asyncio.CancelledError):
                    await captions.run_one(self.request)
                self.db.execute("UPDATE caption_jobs SET due_at = 0")
            await captions.run_one(self.request)
        self.assertIsNone(self.job())

    async def test_unconfirmed_rename_is_retried(self):
        for saved in (
            {"id": "file", "name": "Unexpected.jpg"},
            {"id": "other", "name": "Camp_001_playing-football.jpg"},
        ):
            with self.subTest(saved=saved):
                self.drive.side_effect = [self.file, self.file, saved]
                self.db.execute("UPDATE caption_jobs SET failures = 0, due_at = 0")
                await captions.run_one(self.request)
                job = self.job()
                self.assertIsNotNone(job)
                self.assertEqual(tuple(job), (1, 1))

    async def test_invalid_model_response_is_retried_before_renaming(self):
        self.env.AI.run.return_value = ai_response(200, {"choices": []})
        await captions.run_one(self.request)
        self.assertEqual(tuple(self.job()), (1, 1))
        self.drive.assert_awaited_once()
