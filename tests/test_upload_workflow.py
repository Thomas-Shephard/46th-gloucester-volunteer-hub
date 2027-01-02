from unittest.mock import ANY, patch

import jwt
from anyio.lowlevel import checkpoint
from fastapi import HTTPException
from helpers import CONFIG, sign_in
from upload_helpers import ROOT, IndexTestCase, UploadTestCase, album_ticket

from src.hub import google
from src.hub.group import group
from src.hub.photos import drive, uploads
from src.hub.photos import upload_index as idx

ALBUM = {"root": ROOT, "folder": "folder"}
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files?upload_id=secret"


def upload_body(ticket):
    return {"album": ticket, "index": 0, "size": 10, "sha256": "a" * 64}


class UploadAccessTests(UploadTestCase):
    def test_missing_database_disables_uploads(self):
        del self.env.UPLOADS
        self.assertFalse(self.client.get("/api/config").json()["uploads_enabled"])

    def test_blank_archive_id_disables_uploads(self):
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = ""
        self.assertFalse(self.client.get("/api/config").json()["uploads_enabled"])

    def test_uploads_require_sign_in(self):
        self.assertTrue(self.client.get("/api/config").json()["uploads_enabled"])
        self.client.cookies.clear()
        self.assertEqual(
            self.client.post("/api/uploads/batch", json={"event_id": "camp", "count": 1}).status_code,
            401,
        )

    def test_start_rejects_altered_or_unowned_tickets(self):
        for case, ticket in [("altered", album_ticket() + "x"), ("other user", album_ticket(sub="other"))]:
            with self.subTest(case=case), patch.object(drive, "request_json") as remote:
                self.assertEqual(
                    self.client.post("/api/uploads/start", json=upload_body(ticket)).status_code, 403
                )
                remote.assert_not_awaited()

    def test_start_rejects_invalid_photo_sizes(self):
        body = upload_body(album_ticket())
        for size in (0, 25 * 1024 * 1024 + 1, True, 1.5):
            with self.subTest(size=size):
                response = self.client.post("/api/uploads/start", json={**body, "size": size})
                self.assertEqual(response.status_code, 422)

    def test_start_requires_an_index_inside_the_batch(self):
        body = upload_body(album_ticket())
        del body["index"]
        with patch.object(drive, "request_json") as remote:
            for payload in (body, {**body, "index": 1}):
                with self.subTest(index=payload.get("index")):
                    self.assertEqual(self.client.post("/api/uploads/start", json=payload).status_code, 422)
            remote.assert_not_awaited()

    def test_external_membership_checked_once_per_batch_and_again_on_resume(self):
        sign_in(self.client, internal=False)
        batch = {"album": {"name": "Camp", "year": 2024, "sections": ["Cubs"]}, "count": 2}
        with (
            patch("src.hub.google.volunteer_member", return_value=True) as member,
            patch("src.hub.photos.drive.get_or_create_album", return_value="folder"),
        ):
            result = self.client.post("/api/uploads/batch", json=batch).json()
            album = result["album"]
            headers = {"X-Upload-Access": result["access"]}
            body = upload_body(album)
            with (
                patch("src.hub.photos.drive.verify_folder"),
                patch.object(uploads, "find_or_reserve_photo", return_value=None),
            ):
                denied = self.client.post("/api/uploads/start", json=body)
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(denied.headers["X-Upload-Access"], "expired")
                other_batch = upload_body(album_ticket("other"))
                denied = self.client.post("/api/uploads/start", headers=headers, json=other_batch)
                self.assertEqual(denied.status_code, 403)

                first = self.client.post("/api/uploads/start", headers=headers, json=body)
                self.assertEqual(first.status_code, 200)
                member.assert_awaited_once()

                resumed = self.client.post("/api/uploads/resume", json={"album": album})
                self.assertEqual(resumed.status_code, 200)
                self.assertEqual(member.await_count, 2)

                headers = {"X-Upload-Access": resumed.json()["access"]}
                second = self.client.post("/api/uploads/start", headers=headers, json={**body, "index": 1})
                self.assertEqual(second.status_code, 200)
                self.assertEqual(member.await_count, 2)

    def test_removed_volunteer_cannot_start_or_resume(self):
        sign_in(self.client, internal=False)
        batch = {"album": {"name": "Camp", "year": 2024, "sections": ["Cubs"]}, "count": 1}
        with (
            patch("src.hub.google.volunteer_member", return_value=False) as member,
            patch.object(drive, "get_or_create_album") as create,
        ):
            for action, payload in [
                ("batch", batch),
                ("resume", {"album": album_ticket()}),
            ]:
                with self.subTest(action=action):
                    self.assertEqual(
                        self.client.post("/api/uploads/" + action, json=payload).status_code, 403
                    )
            member.side_effect = HTTPException(502, "Unavailable")
            self.assertEqual(self.client.post("/api/uploads/batch", json=batch).status_code, 503)
            create.assert_not_awaited()


def drive_photo(file_id, checksum, token):
    return {
        "id": file_id,
        "parents": ["folder"],
        "sha256Checksum": checksum,
        "size": "10",
        "appProperties": {"uploadToken": token},
    }


def drive_with_photo(file):
    def lookup(request, path):
        if path.partition("?")[0] != f"files/{file['id']}":
            raise HTTPException(409)
        return file

    return patch.object(drive, "request_json", side_effect=lookup)


class IndexedPhotoTests(IndexTestCase):
    async def test_index_rechecks_drive_content_and_location(self):
        self.db.execute(
            "INSERT INTO photos (root_id, sha256, file_id) VALUES (?,?,?)", (ROOT, "a" * 64, "file")
        )
        good = {
            "id": "file",
            "size": "10",
            "sha256Checksum": "a" * 64,
            "parents": ["folder"],
            "trashed": False,
        }
        for changes in [
            {"id": "other-file"},
            {"size": "11"},
            {"sha256Checksum": "b" * 64},
            {"trashed": True},
            {"sha256Checksum": None},
            {"parents": []},
        ]:
            with (
                self.subTest(changes=changes),
                patch("src.hub.photos.drive.request_json", return_value={**good, **changes}),
                self.assertRaises(HTTPException),
            ):
                await uploads.find_or_reserve_photo(self.request, ALBUM, "a" * 64, 10, "owner")

    async def test_retry_checks_the_original_when_the_matching_jpeg_never_arrived(self):
        await idx.reserve_photo(self.request, ROOT, "first", "one", "a", "original", size=10)
        token = await self.begin_upload("one", "first", 10, owner="a")
        await idx.reserve_photo(self.request, ROOT, "second", "two", "b", "other", size=8)
        self.db.execute("UPDATE photos SET expires_at = 0")
        file = drive_photo("one", "first", token)

        with (
            patch.object(drive, "request_json", side_effect=HTTPException(409)),
            self.assertRaises(HTTPException) as conflict,
        ):
            await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "c", "original")
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertIn("group admin", conflict.exception.detail)

        with drive_with_photo(file):
            result = await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "c", "original")

        self.assertIsNone(result)
        self.assertEqual(
            self.db.execute("SELECT file_id FROM photos WHERE verified_at IS NOT NULL").fetchone()[0], "one"
        )

    async def test_late_transfer_is_not_a_duplicate_of_the_replacement_original(self):
        await idx.reserve_photo(self.request, ROOT, "same", "file", "a", "original-a", size=10)
        token = await self.begin_upload("file", "same", 10, owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        self.assertEqual(
            await idx.reserve_photo(self.request, ROOT, "same", "file", "b", "original-b", size=10), "file"
        )
        file = drive_photo("file", "same", token)
        with (
            patch.object(drive, "request_json", return_value=file),
            patch.object(drive, "new_id", return_value="fresh"),
        ):
            result = await uploads.find_or_reserve_photo(
                self.request, ALBUM, "different", 8, "c", "original-b"
            )
        self.assertEqual(result, "fresh")

    async def test_late_confirmation_clears_a_conflict_for_retry(self):
        await idx.reserve_photo(self.request, ROOT, "first", "one", "a", "old", size=10)
        token = await self.begin_upload("one", "first", 10, owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        await idx.reserve_photo(self.request, ROOT, "first", "one", "b", "new", size=10)
        await idx.reserve_photo(self.request, ROOT, "second", "two", "c", "other", size=8)
        self.db.execute("UPDATE photos SET expires_at = 0")
        file = drive_photo("one", "first", token)

        with (
            drive_with_photo(file),
            patch.object(drive, "new_id") as new_id,
        ):
            with self.assertRaises(HTTPException) as conflict:
                await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "d", "new")
            self.assertEqual(conflict.exception.status_code, 409)
            self.assertIn("try again", conflict.exception.detail)
            result = await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "d", "new")
            self.assertEqual(result, "two")
            new_id.assert_not_awaited()

    async def test_retry_confirms_the_encoding_that_reached_drive(self):
        await idx.reserve_photo(self.request, ROOT, "first", "file", "a", "original", size=10)
        token = await self.begin_upload("file", "first", 10, owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        await idx.reserve_photo(self.request, ROOT, "second", "file", "b", "original", size=8)
        second = await self.begin_upload("file", "second", 8, owner="b")
        file = drive_photo("file", "first", token)
        with (
            patch.object(drive, "verify_folder", return_value={}),
            patch.object(drive, "request_json") as remote,
        ):
            for changes in ({"size": "8"}, {"sha256Checksum": "unrelated"}, {"parents": ["other"]}):
                remote.return_value = {**file, **changes}
                with self.subTest(changes=changes), self.assertRaises(HTTPException):
                    await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "c", "original")
            remote.return_value = file
            result = await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "c", "original")
            self.assertIsNone(result)
        with self.assertRaises(HTTPException):
            await idx.confirm_upload(self.request, ROOT, "second", "file", second, 8, "folder")
        row = self.db.execute(
            "SELECT sha256, original_sha256, stored_size, upload_token FROM photos"
        ).fetchone()
        self.assertEqual(tuple(row), ("first", "original", 10, token))


class UploadWorkflowTests(UploadTestCase):
    def start_upload(self):
        body = upload_body(album_ticket())
        self.enterContext(patch.object(google, "access_token", return_value="test"))
        self.enterContext(patch.object(drive, "verify_folder"))
        with (
            patch.object(drive, "new_id", return_value="file"),
            patch.object(drive, "start_resumable_upload", return_value=UPLOAD_URL) as remote,
        ):
            response = self.client.post("/api/uploads/start", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            meta = remote.await_args_list[0].args[1]
            self.assertNotIn("@", str(meta))
        file = {**meta, "size": "10", "sha256Checksum": body["sha256"]}
        return body, {"receipt": response.json()["receipt"]}, file

    def test_verified_upload_queues_one_caption_when_enabled(self):
        self.env.AI = object()
        _, receipt, file = self.start_upload()
        name = file.pop("name")
        self.assertEqual(name, "Camp_001.jpg")
        jobs = "SELECT file_id, name, sha256 FROM caption_jobs"
        self.assertEqual(self.db.execute(jobs).fetchall(), [])

        with drive_with_photo(file):
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 200)
            self.assertEqual(
                [tuple(row) for row in self.db.execute(jobs)], [(file["id"], name, file["sha256Checksum"])]
            )

            self.db.execute("DELETE FROM caption_jobs")
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 200)
            self.assertEqual(self.db.execute(jobs).fetchall(), [])

    def test_retry_requires_a_known_upload_token(self):
        body, _, file = self.start_upload()
        for properties in ({}, {"uploadToken": "unknown"}):
            with patch(
                "src.hub.photos.drive.request_json", return_value={**file, "appProperties": properties}
            ):
                self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
                self.assertIsNotNone(self.db.execute("SELECT reservation_owner FROM photos").fetchone()[0])

    def test_start_rejects_a_reservation_changed_while_waiting_for_drive(self):
        body = {**upload_body(album_ticket()), "original_sha256": "b" * 64}

        async def start_session(*args):
            self.db.execute("UPDATE photos SET sha256 = ?, stored_size = ?", (digest, size))
            return UPLOAD_URL

        with (
            patch.object(drive, "verify_folder"),
            patch.object(drive, "new_id", return_value="file"),
            patch.object(drive, "start_resumable_upload", start_session),
        ):
            for digest, size in (("c" * 64, body["size"]), (body["sha256"], 8)):
                with self.subTest(digest=digest, size=size):
                    self.db.execute("DELETE FROM photos")
                    response = self.client.post("/api/uploads/start", json=body)
                    self.assertEqual(response.status_code, 409)
                    self.assertIsNone(self.db.execute("SELECT token FROM upload_attempts").fetchone())

    def test_batch_position_accepts_only_the_same_original(self):
        body = upload_body(album_ticket())
        body["original_sha256"] = "b" * 64
        with (
            patch.object(drive, "verify_folder", return_value={"name": "Camp"}),
            patch.object(drive, "new_id", return_value="file"),
            patch.object(drive, "request_json", side_effect=HTTPException(409)),
            patch.object(drive, "start_resumable_upload", return_value=UPLOAD_URL) as upload,
        ):
            first = self.client.post("/api/uploads/start", json=body)
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["url"], UPLOAD_URL)
            body["sha256"] = "c" * 64
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 200)
            for call in upload.await_args_list:
                self.assertEqual(call.args[1]["appProperties"]["originalSha256"], body["original_sha256"])
            body["original_sha256"] = "d" * 64
            body["sha256"] = "e" * 64
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
            self.assertEqual(upload.await_count, 2)

    def test_removed_album_takes_priority_over_an_earlier_photo_lookup_failure(self):
        _, receipt, file = self.start_upload()

        async def removed_album(request, folder):
            await checkpoint()  # Let the photo lookup finish first.
            raise HTTPException(409)

        with (
            patch.object(drive, "verify_folder", side_effect=removed_album),
            patch.object(drive, "request_json", side_effect=[file, HTTPException(502)]),
        ):
            for _ in range(2):
                response = self.client.post("/api/uploads/complete", json=receipt)
                self.assertEqual(response.status_code, 409)
        self.assertIsNone(self.db.execute("SELECT uploader_email FROM photos").fetchone()[0])

    def test_failed_photo_lookup_leaves_upload_unconfirmed(self):
        _, receipt, _ = self.start_upload()
        with patch.object(drive, "request_json", side_effect=HTTPException(502)):
            response = self.client.post("/api/uploads/complete", json=receipt)
        self.assertEqual(response.status_code, 502)
        self.assertIsNone(self.db.execute("SELECT uploader_email FROM photos").fetchone()[0])

    def test_completion_requires_matching_file_id_size_hash_and_parent(self):
        _, receipt, good = self.start_upload()
        for changes in [
            {"id": "other-file"},
            {"appProperties": {}},
            {"size": "11"},
            {"sha256Checksum": "b" * 64},
            {"parents": ["other"]},
            {"trashed": True},
        ]:
            with (
                self.subTest(changes=changes),
                patch("src.hub.photos.drive.request_json", return_value={**good, **changes}),
            ):
                self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 409)
                self.assertIsNone(self.db.execute("SELECT uploader_email FROM photos").fetchone()[0])
        with patch.object(drive, "request_json", return_value=good):
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 200)

    def test_duplicate_preserves_original_uploader(self):
        body, _, file = self.start_upload()
        sign_in(self.client, sub="second", email="second@" + group.domain)
        body["album"] = album_ticket(sub="second")

        with patch.object(drive, "request_json", return_value=file):
            duplicate = self.client.post("/api/uploads/start", json=body)

        self.assertTrue(duplicate.json()["duplicate"])
        self.assertNotIn("@", duplicate.text)
        row = self.db.execute(
            "SELECT uploader_email, upload_album_id, verified_at FROM photos WHERE file_id = 'file'"
        ).fetchone()
        self.assertEqual(row["uploader_email"], "leader@" + group.domain)
        self.assertEqual(row["upload_album_id"], "folder")
        self.assertGreater(row["verified_at"], 0)

    def test_repeating_completion_returns_the_same_verified_result(self):
        _, receipt, file = self.start_upload()
        with patch.object(drive, "request_json", return_value=file):
            first = self.client.post("/api/uploads/complete", json=receipt)
            retry = self.client.post("/api/uploads/complete", json=receipt)

        self.assertEqual(first.json(), {"verified": True})
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), first.json())
        self.assertIsNone(self.db.execute("SELECT 1 FROM caption_jobs").fetchone())

    def test_completion_rejects_invalid_receipts_and_other_accounts(self):
        _, payload, _ = self.start_upload()
        receipt = payload["receipt"]
        claims = jwt.decode(receipt, CONFIG.session_secret, algorithms=["HS256"])
        self.assertEqual(claims["kind"], "upload")
        expired = jwt.encode(claims | {"exp": 1}, CONFIG.session_secret, algorithm="HS256")
        for ticket in (receipt + "x", expired):
            self.assertEqual(
                self.client.post("/api/uploads/complete", json={"receipt": ticket}).status_code, 403
            )
        sign_in(self.client, sub="other")
        self.assertEqual(self.client.post("/api/uploads/complete", json=payload).status_code, 403)
        sign_in(self.client)
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = "other-root"
        self.assertEqual(self.client.post("/api/uploads/complete", json=payload).status_code, 403)

    def test_new_batch_can_retry_an_abandoned_reservation_after_five_minutes(self):
        body, _, _ = self.start_upload()
        body["album"] = album_ticket(folder="other")
        with (
            patch.object(drive, "request_json", side_effect=HTTPException(409)),
            patch.object(drive, "start_resumable_upload", return_value=UPLOAD_URL) as start,
        ):
            blocked = self.client.post("/api/uploads/start", json=body)
            self.assertEqual(blocked.status_code, 409)
            start.assert_not_awaited()
            self.db.execute("UPDATE photos SET expires_at = expires_at - 300")
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 200)
            self.assertEqual(start.await_args_list[0].args[1]["id"], "file")


class DuplicateTests(UploadTestCase):
    def test_duplicate_uses_drive_checksum_and_never_starts_transfer(self):
        ticket = album_ticket()
        file = {
            "id": "existing",
            "size": "10",
            "sha256Checksum": "a" * 64,
            "parents": ["folder"],
            "trashed": False,
        }
        self.db.execute(
            "INSERT INTO photos (root_id, sha256, file_id) VALUES (?,?,?)", (ROOT, "a" * 64, "existing")
        )
        with (
            patch.object(drive, "verify_folder") as verify,
            patch.object(drive, "request_json", return_value=file),
            patch.object(drive, "start_resumable_upload") as upload,
        ):
            response = self.client.post(
                "/api/uploads/start",
                json=upload_body(ticket),
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertIsNone(self.db.execute("SELECT uploader_email FROM photos").fetchone()[0])
        self.assertTrue(response.json()["verified"])
        self.assertNotIn("url", response.json())
        verify.assert_awaited_once()
        upload.assert_not_awaited()

    def test_duplicate_in_another_album_verifies_its_folder_and_skips_upload(self):
        ticket = album_ticket()
        other = {"id": "other-file", "size": "10", "sha256Checksum": "a" * 64, "parents": ["other-album"]}
        self.db.execute(
            "INSERT INTO photos (root_id, sha256, file_id) VALUES (?,?,?)", (ROOT, "a" * 64, "other-file")
        )
        with (
            patch.object(drive, "verify_folder") as verify,
            patch.object(drive, "request_json", return_value=other) as remote,
            patch.object(drive, "start_resumable_upload") as upload,
        ):
            result = self.client.post(
                "/api/uploads/start",
                json=upload_body(ticket),
            )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), {"verified": True, "duplicate": True})
        verify.assert_any_await(ANY, "other-album")
        remote.assert_awaited_once()
        upload.assert_not_awaited()

    async def test_duplicate_checks_stored_size_after_recompression(self):
        original, stored = "a" * 64, "b" * 64
        await idx.reserve_photo(self.request, ROOT, stored, "file", "owner", original, size=7)
        await idx.confirm_upload(
            self.request, ROOT, stored, "file", await self.begin_upload("file", stored, 7, "old"), 7, "old"
        )
        file = {"id": "file", "size": "7", "sha256Checksum": stored, "parents": ["old"]}
        self.enterContext(patch("src.hub.photos.drive.verify_folder", return_value={"name": "New"}))
        ticket = album_ticket("new")
        body = {
            "album": ticket,
            "index": 0,
            "size": 9,
            "sha256": "c" * 64,
            "original_sha256": original,
        }
        with patch("src.hub.photos.drive.request_json", return_value=file):
            response = self.client.post("/api/uploads/start", json=body)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        with patch.object(drive, "request_json", return_value={**file, "size": "9"}) as remote:
            changed = self.client.post("/api/uploads/start", json=body)
            self.assertEqual(changed.status_code, 409)
            self.assertIsInstance(changed.json()["detail"], str)
            remote.assert_awaited_once()
        self.assertEqual(self.db.execute("SELECT count(*) FROM photos").fetchone()[0], 1)
