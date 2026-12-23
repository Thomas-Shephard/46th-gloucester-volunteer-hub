import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from upload_helpers import ROOT, IndexTestCase

from src.hub.photos import upload_index
from tools import index_photos


class ScanTests(unittest.TestCase):
    def test_index_requests_read_only_metadata(self):
        env = {
            "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID": ROOT,
            "GOOGLE_SERVICE_ACCOUNT_EMAIL": "test@example.org",
            "GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY": "test",
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(index_photos, "OUTPUT", Path(tmp) / "seed"),
            patch.dict(os.environ, env),
            patch.object(index_photos.Credentials, "from_service_account_info") as credentials,
            patch.object(index_photos.AuthorizedSession, "get", return_value=Mock(status_code=403)),
            self.assertRaisesRegex(SystemExit, "HTTP 403"),
        ):
            index_photos.main()
        self.assertEqual(
            credentials.call_args.kwargs["scopes"],
            ["https://www.googleapis.com/auth/drive.metadata.readonly"],
        )

    def test_duplicate_checksums_stop_the_scan(self):
        photo = {"id": "one", "mimeType": "image/jpeg", "sha256Checksum": "a" * 64}
        for second in (
            {**photo, "id": "two"},
            {
                "id": "two",
                "mimeType": "image/jpeg",
                "sha256Checksum": "b" * 64,
                "appProperties": {"originalSha256": "a" * 64},
            },
        ):
            with (
                self.subTest(second=second),
                patch.object(index_photos, "get", return_value={"files": [photo, second]}),
                self.assertRaisesRegex(RuntimeError, "Duplicate"),
            ):
                index_photos.list_photos(None, ROOT)

    def test_incomplete_scans_fail_before_creating_an_index(self):
        for page in (
            {"files": [], "incompleteSearch": True},
            {"files": [], "nextPageToken": "repeated"},
            {"files": [{"id": "missing", "mimeType": "image/jpeg"}]},
        ):
            with (
                self.subTest(page=page),
                patch.object(index_photos, "get", side_effect=[page, page]),
                self.assertRaises(RuntimeError),
            ):
                index_photos.list_photos(None, ROOT)

    def test_shared_drive_scan_pages_without_recursing(self):
        pages = [
            {"id": ROOT, "driveId": ROOT, "mimeType": "application/vnd.google-apps.folder"},
            {
                "files": [
                    {"mimeType": "application/vnd.google-apps.folder", "id": "nested"},
                    {"mimeType": "video/mp4", "id": "video", "sha256Checksum": "a" * 64},
                    {"mimeType": "application/pdf", "id": "document"},
                ],
                "nextPageToken": "next",
            },
            {"files": [{"mimeType": "image/jpeg", "id": "file", "sha256Checksum": "b" * 64}]},
        ]
        with patch.object(index_photos, "get", side_effect=pages) as get:
            photos = index_photos.scan(None, ROOT)
        self.assertEqual(photos, [("file", "b" * 64, None)])
        params = get.call_args_list[-1].args[2]
        self.assertEqual(
            (params["corpora"], params["driveId"], params["q"], params["pageToken"]),
            ("drive", ROOT, "trashed=false", "next"),
        )


class SeedTests(IndexTestCase):
    def setUp(self):
        super().setUp()
        self.db.execute("DELETE FROM indexed_roots")
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory())) / "seed"
        self.enterContext(patch.object(index_photos, "OUTPUT", self.output))

    async def test_import_matches_both_original_and_uploaded_photos(self):
        folder = {"id": "nested", "mimeType": "application/vnd.google-apps.folder"}
        photo = {
            "id": "photo",
            "mimeType": "image/jpeg",
            "sha256Checksum": "a" * 64,
            "appProperties": {"originalSha256": "b" * 64},
        }
        pages = [
            {**folder, "id": ROOT, "driveId": "parent-drive"},
            {"files": [folder], "nextPageToken": "next"},
            {"files": []},
            {"files": [photo]},
        ]
        with patch.object(index_photos, "get", side_effect=pages) as get:
            photos = index_photos.scan(None, ROOT)
        self.assertIn("'nested' in parents", get.call_args_list[-1].args[2]["q"])
        index_photos.write_seed(ROOT, photos)
        self.db.executescript((self.output / "001.sql").read_text())
        await upload_index.require_index(self.request, ROOT)
        for digest in ("a" * 64, "b" * 64):
            match = await upload_index.find_photo(self.request, ROOT, digest, None)
            self.assertEqual(
                match,
                {"file_id": "photo", "sha256": "a" * 64, "reservation_owner": None, "stored_size": None},
            )

    async def test_uploads_require_all_import_parts(self):
        photos = [(str(i), f"{i:064x}", None) for i in range(3)]
        with patch.object(index_photos, "PHOTOS_PER_FILE", 2):
            index_photos.write_seed(ROOT, photos)
        first, last = sorted(self.output.glob("*.sql"))
        self.db.executescript(first.read_text())
        self.assertEqual(self.db.execute("SELECT count(*) FROM photos").fetchone()[0], 2)
        self.assertIsNone(self.db.execute("SELECT * FROM indexed_roots").fetchone())
        self.db.executescript(last.read_text())
        await upload_index.require_index(self.request, ROOT)

        self.db.execute("DELETE FROM indexed_roots")
        self.db.execute("DELETE FROM photos")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.executescript(last.read_text())
        self.assertIsNone(self.db.execute("SELECT * FROM indexed_roots").fetchone())
