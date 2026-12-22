import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException, Request
from upload_helpers import ROOT, IndexTestCase

from src.hub.config import LOCAL
from src.hub.photos import drive
from src.hub.photos import upload_index as idx


class DriveRequestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(drive.google, "access_token", return_value="test"))
        self.remote = self.enterContext(patch.object(drive.http, "request"))

    async def test_drive_requires_a_json_object(self):
        self.remote.return_value = drive.http.HttpResponse(200, b'{"id":"file"}')
        self.assertEqual(await drive.request_json(None, "files/file"), {"id": "file"})
        for body in (b"", b"invalid", b"[]"):
            with self.subTest(body=body), self.assertRaises(HTTPException) as error:
                self.remote.return_value = drive.http.HttpResponse(200, body)
                await drive.request_json(None, "files/file")
            self.assertEqual(error.exception.status_code, 502)

    async def test_resumable_upload_requires_a_drive_location_instead_of_json(self):
        url = "https://www.googleapis.com/upload/drive/v3/files?upload_id=example"
        self.remote.return_value = drive.http.HttpResponse(200, b"", url)
        self.assertEqual(
            await drive.start_resumable_upload(None, {"id": "file"}, 10, LOCAL),
            url,
        )
        headers = self.remote.await_args_list[-1].kwargs["headers"]
        self.assertEqual(headers["X-Upload-Content-Type"], "image/jpeg")
        self.assertEqual(headers["X-Upload-Content-Length"], "10")
        for location in (None, "https://[", "https://example.org/upload/drive/v3/files"):
            with self.subTest(location=location), self.assertRaises(HTTPException) as error:
                self.remote.return_value = drive.http.HttpResponse(200, b"", location)
                await drive.start_resumable_upload(None, {}, 10, LOCAL)
            self.assertEqual(error.exception.status_code, 502)


class FolderSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.request = Request({"type": "http", "env": SimpleNamespace(GOOGLE_DRIVE_PHOTO_ARCHIVE_ID=ROOT)})

    async def test_folder_search_checks_later_pages_before_deciding(self):
        first = {"files": [{"id": "one"}], "nextPageToken": "next"}
        with patch.object(drive, "request_json", side_effect=[first, {"files": []}]) as remote:
            self.assertEqual(await drive.find_folder(None, "test"), {"id": "one"})
            self.assertIn("pageToken=next", remote.await_args_list[1].args[1])

    async def test_two_matching_folders_are_rejected(self):
        one, two = {"id": "one"}, {"id": "two"}
        for pages in (
            [{"files": [one, two]}],
            [{"files": [one], "nextPageToken": "next"}, {"files": [two]}],
        ):
            with self.subTest(pages=pages), patch.object(drive, "request_json", side_effect=pages):
                with self.assertRaises(HTTPException) as error:
                    await drive.find_folder(None, "test")
                self.assertEqual(error.exception.status_code, 409)

    async def test_drive_suggestions_skip_moved_folders_and_follow_pages(self):
        def folder(parent):
            return {
                "id": "album",
                "parents": [parent],
                "name": "2024-07-01 Walk",
                "appProperties": {"album": "manual:key"},
            }

        pages = [
            {"files": [folder("outside")], "nextPageToken": "next"},
            {"parents": []},
            {"files": [folder("outside"), folder("inside")]},
            {"name": "Cubs", "parents": [ROOT]},
        ]
        with patch("src.hub.photos.drive.request_json", side_effect=pages) as remote:
            found = await drive.dated_albums(self.request, date(2024, 7, 1), exclude=set())
        self.assertEqual(found, {"manual:key": ("album", ["Photos", "2024", "Cubs", "2024-07-01 Walk"])})
        self.assertIn("pageToken=next", remote.await_args_list[2].args[1])

    async def test_drive_suggestions_stop_on_repeated_or_endless_pages(self):
        for tokens in (["a", "b", "a"], [str(i) for i in range(drive.MAX_ALBUM_PAGES)]):
            pages = [{"files": [], "nextPageToken": token} for token in tokens]
            with (
                self.subTest(tokens=tokens),
                patch("src.hub.photos.drive.request_json", side_effect=pages) as remote,
            ):
                with self.assertRaises(HTTPException) as error:
                    await drive.dated_albums(self.request, date(2024, 7, 1), exclude=set())
                self.assertEqual(error.exception.status_code, 503)
                self.assertEqual(remote.await_count, len(tokens))

    async def test_folder_outside_archive_is_rejected(self):
        with (
            patch("src.hub.photos.drive.request_json", return_value={"parents": []}),
            self.assertRaises(HTTPException),
        ):
            await drive.verify_folder(self.request, "moved")

    async def test_incomplete_search_is_not_an_empty_result(self):
        with patch("src.hub.photos.drive.request_json", return_value={"files": [], "incompleteSearch": True}):
            with self.assertRaises(HTTPException) as error:
                await drive.find_folder(None, "test")
            self.assertEqual(error.exception.status_code, 503)


class AlbumFolderTests(IndexTestCase):
    async def test_renamed_event_reuses_album_without_creating_or_renaming_files(self):
        with (
            patch("src.hub.photos.drive.find_folder", return_value={"id": "existing"}) as find,
            patch("src.hub.photos.drive.verify_folder") as check,
            patch("src.hub.photos.drive.request_json") as remote,
        ):
            result = await drive.get_or_create_album(
                self.request, ["2026", "Cubs", "2026-07-01 New title"], "live:stable-id"
            )
            self.assertEqual(result, "existing")
            self.assertIn("live:stable-id", find.call_args.args[1])
            check.assert_awaited_once_with(self.request, "existing")
            remote.assert_not_awaited()

    async def test_stale_reservation_is_repaired_without_overwriting_a_concurrent_change(self):
        slot = "album:live:camp"
        await idx.reserve_folder(self.request, ROOT, slot, "stale")
        with (
            patch.object(drive, "find_folder", return_value={"id": "current"}),
            patch.object(drive, "request_json", side_effect=[{"trashed": True}, {"parents": [ROOT]}]),
        ):
            folder = await drive.get_or_create_album(self.request, ["Camp"], "live:camp")
        self.assertEqual(folder, "current")
        self.assertEqual(await idx.find_folder(self.request, ROOT, slot), "current")
        winner = await idx.reserve_folder(self.request, ROOT, slot, "other", previous="stale")
        self.assertEqual(winner, "current")

    async def test_only_a_creation_conflict_reuses_the_reserved_folder(self):
        self.enterContext(patch.object(drive.google, "access_token", return_value="test"))
        self.enterContext(patch.object(drive, "find_folder", return_value=None))
        new_id = self.enterContext(patch.object(drive, "new_id", return_value="folder"))
        remote = self.enterContext(patch.object(drive.http, "request"))
        remote.return_value = drive.http.HttpResponse(404, b"")
        with self.assertRaises(HTTPException) as error:
            await drive.get_or_create_album(self.request, ["Camp"], "live:camp")
        self.assertEqual(error.exception.status_code, 502)
        remote.side_effect = [
            drive.http.HttpResponse(404, b""),
            drive.http.HttpResponse(409, b""),
            drive.http.HttpResponse(200, b'{"parents":["test-folder"]}'),
        ]
        folder = await drive.get_or_create_album(self.request, ["Camp"], "live:camp")
        self.assertEqual(folder, "folder")
        new_id.assert_awaited_once()

    async def test_reserved_section_must_still_match_its_name_and_year(self):
        await idx.reserve_folder(self.request, ROOT, "path:year/Cubs", "section")
        for name, parent in [("Scouts", "year"), ("Cubs", "other-year"), ("Cubs", "year")]:
            with (
                self.subTest(name=name, parent=parent),
                patch.object(drive, "find_folder", side_effect=[None, {"id": "year"}, None]),
                patch.object(drive, "new_id", return_value="album") as new_id,
                patch.object(drive, "verify_folder", side_effect=[{"name": name, "parents": [parent]}, {}]),
                patch.object(
                    drive, "request_json", side_effect=[HTTPException(409, "Conflict"), {"id": "album"}]
                ) as remote,
            ):
                album = drive.get_or_create_album(self.request, ["2026", "Cubs", "Camp"], "live:camp")
                if (name, parent) != ("Cubs", "year"):
                    with self.assertRaises(HTTPException) as error:
                        await album
                    self.assertEqual(error.exception.status_code, 409)
                    new_id.assert_not_awaited()
                    remote.assert_awaited_once()
                else:
                    folder = await album
                    self.assertEqual(folder, "album")
                    self.assertEqual(remote.await_args_list[-1].args[3]["parents"], ["section"])

    async def test_cached_album_is_checked_again_before_reuse(self):
        await idx.reserve_folder(self.request, ROOT, "album:live:camp", "folder")
        with patch.object(drive, "request_json", return_value={"parents": [ROOT]}):
            self.assertEqual(await drive.get_or_create_album(self.request, ["Camp"], "live:camp"), "folder")

        with (
            patch.object(drive, "request_json", return_value={"parents": [ROOT], "trashed": True}),
            patch.object(drive, "find_folder", return_value={"id": "folder"}),
            self.assertRaises(HTTPException) as error,
        ):
            await drive.get_or_create_album(self.request, ["Camp"], "live:camp")
        self.assertEqual(error.exception.status_code, 409)
