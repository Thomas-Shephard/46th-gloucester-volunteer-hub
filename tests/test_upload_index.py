import asyncio
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException, Request
from upload_helpers import ROOT, IndexTestCase, initialise_index

from src.hub.photos import upload_index as idx


class UploadIndexTests(IndexTestCase):
    async def test_confirmation_clears_only_attempts_for_that_photo(self):
        await idx.reserve_photo(self.request, ROOT, "hash", "file", "owner", size=10)
        first = await self.begin_upload("file", "hash", 10)
        await self.begin_upload("file", "hash", 10)
        await idx.reserve_photo(self.request, ROOT, "other", "another-file", "owner", size=10)
        other = await self.begin_upload("another-file", "other", 10)

        await idx.confirm_upload(self.request, ROOT, "hash", "file", first, 10, "folder")

        remaining = self.db.execute("SELECT token FROM upload_attempts")
        self.assertEqual([row["token"] for row in remaining], [other])

    async def test_repeated_confirmation_requires_the_same_album(self):
        await idx.reserve_photo(self.request, ROOT, "hash", "file", "owner", size=10)
        token = await self.begin_upload("file", "hash", 10)
        await idx.confirm_upload(self.request, ROOT, "hash", "file", token, 10, "folder")

        with self.assertRaises(HTTPException) as error:
            await idx.confirm_upload(self.request, ROOT, "hash", "file", token, 10, "other")
        self.assertEqual(error.exception.status_code, 409)

    async def test_claim_retries_keep_id_and_verified_rows_cannot_be_claimed(self):
        async def claim(owner):
            match = await idx.find_photo(self.request, ROOT, "hash", None)
            file_id = match["file_id"] if match else owner + "-id"
            return await idx.reserve_photo(self.request, ROOT, "hash", file_id, owner, size=10)

        self.assertEqual(await claim("a"), "a-id")
        self.assertIsNone(await claim("b"))

        self.assertEqual(await claim("a"), "a-id")
        self.db.execute("UPDATE photos SET expires_at = 0")
        self.assertEqual(await claim("b"), "a-id")
        await idx.confirm_upload(
            self.request,
            ROOT,
            "hash",
            "a-id",
            await self.begin_upload("a-id", "hash", 10, owner="b"),
            10,
            "folder",
        )
        self.assertIsNone(await claim("b"))
        with self.assertRaises(HTTPException) as error:
            await self.begin_upload("a-id", "hash", 10, owner="b")
        self.assertEqual(error.exception.status_code, 409)

    async def test_original_and_compressed_uploads_cannot_reserve_the_same_photo(self):
        self.assertTrue(
            await idx.reserve_photo(self.request, ROOT, "small", "file", "a", "original", size=10)
        )
        self.assertIsNone(await idx.reserve_photo(self.request, ROOT, "original", "other", "b", size=10))
        self.assertTrue(await idx.reserve_photo(self.request, ROOT, "full", "third", "c", size=10))
        self.assertIsNone(
            await idx.reserve_photo(self.request, ROOT, "compressed", "fourth", "d", "full", size=10)
        )

    async def test_pending_transfer_keeps_its_hash_until_confirmation(self):
        await idx.reserve_photo(self.request, ROOT, "first", "file", "a", "original", size=10)
        token = await self.begin_upload("file", "first", 10, owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        self.assertEqual(
            await idx.reserve_photo(self.request, ROOT, "second", "file", "b", "original", size=8), "file"
        )

        self.assertIsNone(await idx.reserve_photo(self.request, ROOT, "first", "other", "c", size=10))
        match = await idx.find_photo(self.request, ROOT, "first", None)
        assert match is not None
        self.assertEqual(match["file_id"], "file")
        await idx.confirm_upload(self.request, ROOT, "first", "file", token, 10, "folder")

    async def test_conflicting_expired_reservations_cannot_be_combined(self):
        await idx.reserve_photo(self.request, ROOT, "first", "one", "a", "original-a", size=10)
        await idx.reserve_photo(self.request, ROOT, "second", "two", "b", "original-b", size=8)
        self.db.execute("UPDATE photos SET expires_at = 0")
        self.assertIsNone(
            await idx.reserve_photo(self.request, ROOT, "second", "two", "c", "original-a", size=8)
        )

    async def test_failed_caption_scheduling_rolls_back_verification(self):
        await idx.reserve_photo(self.request, ROOT, "hash", "file", "owner", size=10)
        token = await self.begin_upload("file", "hash", 10)
        self.db.execute("UPDATE upload_attempts SET pending_name = 'Camp.jpg'")
        self.db.execute("""
            CREATE TRIGGER fail_caption BEFORE INSERT ON caption_jobs
            BEGIN SELECT RAISE(ABORT, 'caption failure'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            await idx.confirm_upload(self.request, ROOT, "hash", "file", token, 10, "folder")
        row = self.db.execute("SELECT reservation_owner, uploader_email FROM photos").fetchone()
        self.assertEqual(tuple(row), ("owner", None))
        self.db.execute("DROP TRIGGER fail_caption")
        await idx.confirm_upload(self.request, ROOT, "hash", "file", token, 10, "folder")
        self.assertEqual(self.db.execute("SELECT name FROM caption_jobs").fetchone()[0], "Camp.jpg")

    async def test_confirmation_restores_the_winning_original_when_stored_bytes_match(self):
        await idx.reserve_photo(self.request, ROOT, "same", "file", "a", "original-a", size=10)
        token = await self.begin_upload("file", "same", 10, owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        await idx.reserve_photo(self.request, ROOT, "same", "file", "b", "original-b", size=10)
        with self.assertRaises(HTTPException):
            await self.begin_upload("file", "same", 10, owner="a")
        await idx.confirm_upload(self.request, ROOT, "same", "file", token, 10, "folder")
        self.assertEqual(self.db.execute("SELECT original_sha256 FROM photos").fetchone()[0], "original-a")

    async def test_expired_positions_are_removed_without_clearing_active_batches(self):
        self.db.execute(
            "INSERT INTO batch_positions VALUES ('expired', 'a', 0), ('active', 'b', unixepoch()+600)"
        )
        await idx.prepare_batch(self.request, ROOT)
        self.assertEqual([row[0] for row in self.db.execute("SELECT owner FROM batch_positions")], ["active"])

    def test_independent_connections_share_album_numbers_and_claims(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.sqlite"
            db = sqlite3.connect(path)
            initialise_index(db)
            db.commit()
            db.close()
            barrier = Barrier(5)

            async def upload(n):
                db = sqlite3.connect(path, isolation_level=None)
                db.execute("PRAGMA foreign_keys = ON")
                db.row_factory = sqlite3.Row
                try:
                    env = SimpleNamespace(UPLOADS=db)
                    request = Request({"type": "http", "env": env})
                    barrier.wait(timeout=5)
                    folder = await idx.reserve_folder(request, ROOT, "album:camp", str(n))
                    first = await idx.reserve_numbers(request, ROOT, folder, 3)
                    claim = await idx.reserve_photo(request, ROOT, "hash", str(n), str(n), size=10)
                    return folder, first, bool(claim)
                finally:
                    db.close()

            with ThreadPoolExecutor(5) as pool:
                folders, starts, claims = zip(*pool.map(lambda n: asyncio.run(upload(n)), range(5)))
            self.assertEqual(len(set(folders)), 1)
            self.assertEqual(sorted(starts), [1, 4, 7, 10, 13])
            self.assertEqual(sum(claims), 1)
