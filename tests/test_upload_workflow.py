import unittest
from unittest.mock import patch

from fastapi import HTTPException
from helpers import CONFIG, sign_in
from upload_helpers import ROOT, IndexTestCase, UploadTestCase, album_ticket

from src.hub import auth
from src.hub.group import group
from src.hub.photos import drive, uploads
from src.hub.photos import upload_index as idx

ALBUM = {"root": ROOT, "folder": "folder"}
PHOTO = {"name": "renamed.jpg", "size": 10}
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files?upload_id=secret"


def upload_body(ticket):
    return {"album": ticket, "index": 0, "photo": PHOTO, "sha256": "a" * 64}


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
            self.client.post(
                "/api/uploads/batch", json={"event_id": "camp", "photos": [{"name": "a.jpg", "size": 10}]}
            ).status_code,
            401,
        )

    def test_start_rejects_altered_or_unowned_tickets(self):
        for case, ticket in [("altered", album_ticket() + "x"), ("other user", album_ticket(sub="other"))]:
            with self.subTest(case=case), patch.object(drive, "request_json") as remote:
                self.assertEqual(
                    self.client.post("/api/uploads/start", json=upload_body(ticket)).status_code, 403
                )
                remote.assert_not_awaited()

    def test_start_requires_lowercase_jpg_extension(self):
        body = upload_body(album_ticket())
        for name in ("camp.jpeg", "camp.JPG", "camp.heic", "camp.png"):
            with self.subTest(name=name):
                body["photo"] = {"name": name, "size": 10}
                self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 422)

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
        batch = {"album": {"name": "Camp", "year": 2024, "sections": ["Cubs"]}, "photos": [PHOTO, PHOTO]}
        with (
            patch("src.hub.google.volunteer_member", return_value=True) as member,
            patch("src.hub.photos.drive.get_or_create_album", return_value="folder"),
            patch("src.hub.photos.upload_index.reserve_numbers", return_value=1),
        ):
            result = self.client.post("/api/uploads/batch", json=batch).json()
            album = result["album"]
            headers = {"X-Upload-Access": result["access"]}
            body = upload_body(album)
            with (
                patch("src.hub.photos.drive.verify_folder"),
                patch(
                    "src.hub.photos.uploads.find_or_reserve_photo",
                    return_value=({"verified": True, "duplicate": True}, None),
                ),
            ):
                self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 403)
                for i in range(2):
                    self.assertEqual(
                        self.client.post(
                            "/api/uploads/start", headers=headers, json={**body, "index": i}
                        ).status_code,
                        200,
                    )
            member.assert_awaited_once()
            self.assertEqual(self.client.post("/api/uploads/resume", json={"album": album}).status_code, 200)
            self.assertEqual(member.await_count, 2)

    def test_removed_volunteer_cannot_start_or_resume(self):
        sign_in(self.client, internal=False)
        batch = {"album": {"name": "Camp", "year": 2024, "sections": ["Cubs"]}, "photos": [PHOTO]}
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


class FilenameTests(unittest.TestCase):
    def test_filename_uses_album_number_and_safe_caption(self):
        data = {"prefix": "2026-10-16_Camp", "first": 12}
        self.assertEqual(uploads.upload_name(data, 1, ""), "2026-10-16_Camp_013.jpg")
        self.assertEqual(
            uploads.upload_name(data, 0, "../Trees / & tents"),
            "2026-10-16_Camp_012_trees-tents.jpg",
        )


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

    async def test_retry_confirms_the_encoding_that_reached_drive(self):
        await idx.reserve_photo(self.request, ROOT, "first", "file", "a", "original", 10)
        token = await self.begin_upload("file", owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        await idx.reserve_photo(self.request, ROOT, "second", "file", "b", "original", 8)
        second = await self.begin_upload("file", owner="b")
        file = {
            "id": "file",
            "parents": ["folder"],
            "sha256Checksum": "first",
            "size": "10",
            "appProperties": {"uploadToken": token},
        }
        with (
            patch.object(drive, "verify_folder", return_value={}),
            patch.object(drive, "request_json") as remote,
        ):
            for changes in ({"size": "8"}, {"sha256Checksum": "second"}, {"parents": ["other"]}):
                remote.return_value = {**file, **changes}
                with self.subTest(changes=changes), self.assertRaises(HTTPException):
                    await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "c", "original")
            remote.return_value = file
            result = await uploads.find_or_reserve_photo(self.request, ALBUM, "second", 8, "c", "original")
            self.assertTrue(result[0]["duplicate"])
        with self.assertRaises(HTTPException):
            await idx.confirm_upload(self.request, ROOT, "second", "file", second, 8, "folder")
        row = self.db.execute(
            "SELECT sha256, original_sha256, stored_size, upload_token FROM photos"
        ).fetchone()
        self.assertEqual(tuple(row), ("first", "original", 10, token))


class UploadWorkflowTests(UploadTestCase):
    def start_upload(self):
        body = upload_body(album_ticket())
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

    def test_retry_requires_a_known_upload_token(self):
        body, _, file = self.start_upload()
        for properties in ({}, {"uploadToken": "unknown"}):
            with patch(
                "src.hub.photos.drive.request_json", return_value={**file, "appProperties": properties}
            ):
                self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
                self.assertIsNotNone(self.db.execute("SELECT reservation_owner FROM photos").fetchone()[0])

    def test_batch_position_accepts_only_the_same_original(self):
        body = upload_body(album_ticket())
        body["original_sha256"] = "b" * 64
        with (
            patch.object(drive, "verify_folder", return_value={"name": "Camp"}),
            patch.object(drive, "new_id", return_value="file"),
            patch.object(drive, "request_json", side_effect=HTTPException(409)),
            patch.object(drive, "start_resumable_upload", return_value="https://example.test") as upload,
        ):
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 200)
            body["sha256"] = "c" * 64
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 200)
            body["original_sha256"] = "d" * 64
            body["sha256"] = "e" * 64
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
            self.assertEqual(upload.await_count, 2)

    def test_completion_requires_matching_size_hash_and_parent(self):
        _, receipt, good = self.start_upload()
        for changes in [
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

    async def test_audit_attributes_interrupted_transfer_to_original_account(self):
        body, receipt, file = self.start_upload()
        self.db.execute("UPDATE upload_attempts SET expires_at = 0")
        await idx.prepare_batch(self.request, ROOT)
        sign_in(self.client, sub="second", email="second@" + group.domain)
        body["album"] = album_ticket(sub="second")
        with patch("src.hub.photos.drive.request_json", return_value=file):
            duplicate = self.client.post("/api/uploads/start", json=body)
            self.assertTrue(duplicate.json()["duplicate"])
            self.assertNotIn("@", duplicate.text)
            sign_in(self.client)
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 200)
        self.assertFalse(self.db.execute("SELECT * FROM upload_attempts").fetchall())
        self.assertEqual(self.client.post("/api/uploads/recover", json=receipt).status_code, 409)
        row = self.db.execute(
            "SELECT file_id, uploader_email, upload_album_id, verified_at FROM photos"
        ).fetchone()
        self.assertEqual(row[:3], ("file", "leader@" + group.domain, "folder"))
        self.assertGreater(row["verified_at"], 0)

    def test_recovery_requires_the_original_account_batch_and_pending_attempt(self):
        body, payload, _ = self.start_upload()
        receipt = payload["receipt"]
        claims = auth.verify_token(receipt, CONFIG, "upload")
        assert claims is not None
        self.assertNotIn("url", claims)

        def recover(ticket=receipt, access=""):
            return self.client.post(
                "/api/uploads/recover", json={"receipt": ticket}, headers={"X-Upload-Access": access}
            )

        expected = {"url": UPLOAD_URL, "mime": "image/jpeg", "sha256": body["sha256"]}
        self.assertEqual(recover().json(), expected)
        self.assertEqual(recover(receipt + "x").status_code, 403)
        self.assertEqual(recover(auth.sign_token(claims, CONFIG, "upload", -1)).status_code, 403)
        sign_in(self.client, sub="other")
        self.assertEqual(recover().status_code, 403)
        sign_in(self.client, internal=False)
        self.assertEqual(recover().status_code, 403)
        self.assertEqual(
            recover(access=uploads.upload_access(CONFIG, "another batch", "leader")).status_code, 403
        )
        self.assertEqual(
            recover(access=uploads.upload_access(CONFIG, body["album"], "leader")).json(), expected
        )
        sign_in(self.client)
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = "other-root"
        self.assertEqual(recover().status_code, 403)
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = ROOT
        self.db.execute("UPDATE upload_attempts SET expires_at = 0")
        self.assertEqual(recover().status_code, 409)
        self.client.cookies.clear()
        self.assertEqual(recover().status_code, 401)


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

    def test_duplicate_links_to_its_existing_album(self):
        ticket = album_ticket()
        other = {"id": "other-file", "size": "10", "sha256Checksum": "a" * 64, "parents": ["other-album"]}
        other["imageMediaMetadata"] = {"time": "2026:10:16 14:32:00"}
        self.db.execute(
            "INSERT INTO photos (root_id, sha256, file_id) VALUES (?,?,?)", (ROOT, "a" * 64, "other-file")
        )
        with (
            patch.object(drive, "verify_folder", return_value={"name": "Summer camp"}),
            patch.object(drive, "request_json", return_value=other) as remote,
            patch.object(drive, "start_resumable_upload") as upload,
        ):
            result = self.client.post(
                "/api/uploads/start",
                json=upload_body(ticket),
            )
        self.assertEqual(result.status_code, 200)
        detail = result.json()
        self.assertTrue(detail["duplicate"])
        self.assertEqual(detail["current_album"], "Summer camp")
        self.assertEqual(detail["current_url"], drive.FOLDER_URL + "other-album")
        self.assertEqual(detail["taken_at"], "2026:10:16 14:32:00")
        remote.assert_awaited_once()
        upload.assert_not_awaited()

    async def test_duplicate_checks_stored_size_after_recompression(self):
        original, stored = "a" * 64, "b" * 64
        await idx.reserve_photo(self.request, ROOT, stored, "file", "owner", original, 7)
        await idx.confirm_upload(
            self.request, ROOT, stored, "file", await self.begin_upload("file", "old"), 7, "old"
        )
        file = {"id": "file", "size": "7", "sha256Checksum": stored, "parents": ["old"]}
        self.enterContext(patch("src.hub.photos.drive.verify_folder", return_value={"name": "New"}))
        ticket = album_ticket("new")
        body = {
            "album": ticket,
            "index": 0,
            "photo": {"name": "copy.jpg", "size": 9},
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
