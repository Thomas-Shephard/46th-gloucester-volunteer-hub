import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from upload_helpers import ROOT, IndexTestCase

from src.hub import google, http
from src.hub.photos import drive, upload_index
from tools import index_drive


class ScanTests(unittest.IsolatedAsyncioTestCase):
    async def test_index_uses_metadata_only_and_rejects_duplicate_checksums(self):
        file = {"id": "one", "mimeType": "image/jpeg", "sha256Checksum": "a" * 64}

        body = json.dumps({"files": [file, {**file, "id": "two"}]}).encode()
        with (
            patch.object(google, "access_token", return_value="test") as token,
            patch.object(http, "request", return_value=http.HttpResponse(200, body)) as get,
        ):
            with self.assertRaisesRegex(RuntimeError, "Duplicate"):
                await index_drive.list_photos(None, "root")
            self.assertTrue(get.await_args_list[0].args[0].startswith(drive.API + "files?"))
            self.assertEqual(get.await_args_list[0].kwargs["headers"]["Authorization"], "Bearer test")
            self.assertEqual(
                token.await_args_list[-1].args[1], "https://www.googleapis.com/auth/drive.metadata.readonly"
            )

    async def test_incomplete_scans_fail_before_creating_an_index(self):
        for page in (
            {"files": [], "incompleteSearch": True},
            {"files": [], "nextPageToken": "repeated"},
            {"files": [{"id": "missing", "mimeType": "image/jpeg"}]},
        ):
            with (
                self.subTest(page=page),
                patch.object(index_drive, "get", side_effect=[page, page]),
                self.assertRaises(RuntimeError),
            ):
                await index_drive.list_photos(None, ROOT)

    async def test_shared_drive_scan_pages_without_recursing(self):
        pages = [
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
        with patch("tools.index_drive.get", side_effect=pages) as get:
            photos = await index_drive.list_photos(None, ROOT, shared_drive=True)
        self.assertEqual(photos, [("file", "b" * 64, None)])
        params = get.await_args_list[-1].args[2]
        self.assertEqual(
            (params["corpora"], params["driveId"], params["q"], params["pageToken"]),
            ("drive", ROOT, "trashed=false", "next"),
        )


class SeedTests(IndexTestCase):
    async def test_import_matches_both_original_and_uploaded_photos(self):
        folder = {"id": "nested", "mimeType": "application/vnd.google-apps.folder"}
        photo = {
            "id": "photo",
            "mimeType": "image/jpeg",
            "sha256Checksum": "a" * 64,
            "appProperties": {"originalSha256": "b" * 64},
        }
        pages = [
            {**folder, "id": ROOT},
            {"files": [folder], "nextPageToken": "next"},
            {"files": []},
            {"files": [photo]},
        ]
        with tempfile.TemporaryDirectory() as tmp, patch("tools.index_drive.get", side_effect=pages) as get:
            output = Path(tmp) / "seed"
            with patch.object(index_drive, "OUTPUT", output):
                index_drive.write_seed(ROOT, await index_drive.scan(None, ROOT))
            self.assertEqual(get.await_count, 4)
            self.assertIn("'nested' in parents", get.await_args_list[-1].args[2]["q"])
            self.db.execute("DELETE FROM indexed_roots")
            self.db.executescript((output / "001.sql").read_text())
        await upload_index.require_index(self.request, ROOT)
        for digest in ("a" * 64, "b" * 64):
            match = await upload_index.find_photo(self.request, ROOT, digest, None)
            self.assertEqual(
                match,
                {"file_id": "photo", "sha256": "a" * 64, "reservation_owner": None, "stored_size": None},
            )

    async def test_uploads_require_all_import_parts(self):
        photos = [(str(i), f"{i:064x}", None) for i in range(3)]
        self.db.execute("DELETE FROM indexed_roots")
        with tempfile.TemporaryDirectory() as tmp, patch.object(index_drive, "PHOTOS_PER_FILE", 2):
            output = Path(tmp) / "seed"
            with patch.object(index_drive, "OUTPUT", output):
                index_drive.write_seed(ROOT, photos)
            first, last = sorted(output.glob("*.sql"))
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
