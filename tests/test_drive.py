import asyncio
import json
import secrets
import sqlite3
import tempfile
import unittest
from datetime import date as CalendarDate
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import Request
from helpers import CONFIG, ENV, hub_client, sign_in

from src.hub import auth, catchup, drive, google
from src.hub import upload_index as idx
from src.hub.config import LOCAL
from src.hub.group import group
from src.hub.scoutworks import Event
from tools import index_drive

ROOT = "test-folder"


async def sqlite_query(request, sql, *args):
    row = request.scope["env"].UPLOADS.execute(sql, args).fetchone()
    return dict(row) if row else None


def album_ticket(folder="folder", *, sub="leader", first=1):
    return auth.sign_token(
        {"sub": sub, "root": ROOT, "folder": folder, "prefix": "Camp", "first": first, "count": 1},
        CONFIG,
        "album",
        600,
    )


class DriveTests(unittest.TestCase):
    def test_index_uses_metadata_only_and_rejects_duplicate_checksums(self):
        file = {"id": "one", "mimeType": "image/jpeg", "sha256Checksum": "a" * 64}

        body = json.dumps({"files": [file, {**file, "id": "two"}]}).encode()
        with (
            patch.object(google, "access_token", return_value="test") as token,
            patch("src.hub.http.request", return_value=index_drive.http.HttpResponse(200, body)) as get,
        ):
            with self.assertRaisesRegex(RuntimeError, "duplicate"):
                asyncio.run(index_drive.list_photos(None, "root"))
            self.assertTrue(get.await_args_list[0].args[0].startswith(drive.API + "files?"))
            self.assertEqual(get.await_args_list[0].kwargs["headers"]["Authorization"], "Bearer test")
            self.assertEqual(
                token.await_args_list[-1].args[1], "https://www.googleapis.com/auth/drive.metadata.readonly"
            )

    def test_shared_drive_scan_pages_without_recursing(self):
        pages = [
            {
                "files": [{"mimeType": "application/vnd.google-apps.folder", "id": "nested"}],
                "nextPageToken": "next",
            },
            {"files": [{"mimeType": "image/jpeg", "id": "file", "sha256Checksum": "b" * 64}]},
        ]
        with patch("tools.index_drive.get", side_effect=pages) as get:
            photos = asyncio.run(index_drive.list_photos(None, ROOT, shared_drive=True))
        self.assertEqual(photos, {"b" * 64: "file"})
        params = get.await_args_list[-1].args[2]
        self.assertEqual(
            (params["corpora"], params["driveId"], params["q"], params["pageToken"]),
            ("drive", ROOT, "trashed=false", "next"),
        )

    def test_index_seed_round_trip(self):
        folder = {"id": "nested", "mimeType": "application/vnd.google-apps.folder"}
        photo = {"id": "photo", "mimeType": "image/jpeg", "sha256Checksum": "a" * 64}
        pages = [
            {**folder, "id": ROOT},
            {"files": [folder], "nextPageToken": "next"},
            {"files": []},
            {"files": [photo]},
        ]
        with tempfile.TemporaryDirectory() as tmp, patch("tools.index_drive.get", side_effect=pages) as get:
            output = Path(tmp) / "seed.sql"
            with patch.object(index_drive, "OUTPUT", output):
                index_drive.write_seed(ROOT, asyncio.run(index_drive.scan(None, ROOT)))
            self.assertEqual(get.await_count, 4)
            self.assertIn("'nested' in parents", get.await_args_list[-1].args[2]["q"])
            self.db.execute("DELETE FROM indexed_roots")
            self.db.executescript(output.read_text())
            self.assertEqual(
                self.db.execute("SELECT root_id, sha256, file_id FROM photos").fetchone()[:],
                (ROOT, "a" * 64, "photo"),
            )
            self.assertEqual(self.db.execute("SELECT root_id FROM indexed_roots").fetchone()[0], ROOT)

    def test_renamed_event_reuses_album_without_creating_or_renaming_files(self):
        with (
            patch("src.hub.drive.find_folder", return_value={"id": "existing"}) as find,
            patch("src.hub.drive.verify_folder") as check,
            patch("src.hub.drive.request_json") as remote,
        ):
            result = asyncio.run(
                drive.get_or_create_album(
                    self.request, ["2026", "Cubs", "2026-07-01 New title"], "live:stable-id"
                )
            )
            self.assertEqual(result, "existing")
            self.assertIn("live:stable-id", find.call_args.args[1])
            check.assert_awaited_once_with(self.request, "existing")
            remote.assert_not_awaited()

    def setUp(self):
        self.enterContext(patch.object(group, "founding_year", 1980))
        self.enterContext(patch.object(group, "album_sections", ("Cubs", "Scouts")))
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        for migration in sorted(Path("migrations").glob("*.sql")):
            self.db.executescript(migration.read_text())
        self.db.execute("INSERT INTO indexed_roots (root_id) VALUES (?)", (ROOT,))
        self.enterContext(patch.object(idx, "query", sqlite_query))
        self.env = SimpleNamespace(
            **ENV,
            GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY="configured",
            GOOGLE_SERVICE_ACCOUNT_EMAIL="test@example.org",
            GOOGLE_DRIVE_PHOTO_ARCHIVE_ID=ROOT,
            UPLOADS=self.db,
        )
        self.request = Request({"type": "http", "env": self.env})
        self.client = hub_client(self.env, headers={"Origin": LOCAL})
        sign_in(self.client)

    def begin_upload(self, file_id, folder="folder", owner="owner"):
        self.request.state.session = SimpleNamespace(user=SimpleNamespace(email="leader@example.org"))
        token = secrets.token_hex(16)
        asyncio.run(
            idx.record_attempt(
                self.request, token, ROOT, file_id, folder, "https://example.test", 600, "", owner
            )
        )
        return token

    def test_drive_requires_a_json_object(self):
        self.enterContext(patch.object(drive.google, "access_token", return_value="test"))
        remote = self.enterContext(patch.object(drive.http, "request"))
        remote.return_value = drive.http.HttpResponse(200, b'{"id":"file"}')
        self.assertEqual(asyncio.run(drive.request_json(self.request, "files/file")), {"id": "file"})
        for body in (b"", b"invalid", b"[]"):
            with self.subTest(body=body), self.assertRaises(auth.HTTPException) as error:
                remote.return_value = drive.http.HttpResponse(200, body)
                asyncio.run(drive.request_json(self.request, "files/file"))
            self.assertEqual(error.exception.status_code, 502)

    def test_stale_reservation_is_repaired_without_overwriting_a_concurrent_change(self):
        slot = "album:live:camp"
        asyncio.run(idx.reserve_folder(self.request, ROOT, slot, "stale"))
        with (
            patch.object(drive, "find_folder", return_value={"id": "current"}),
            patch.object(drive, "request_json", side_effect=[{"trashed": True}, {"parents": [ROOT]}]),
        ):
            folder = asyncio.run(drive.get_or_create_album(self.request, ["Camp"], "live:camp"))
        self.assertEqual(folder, "current")
        self.assertEqual(asyncio.run(idx.find_folder(self.request, ROOT, slot)), "current")
        winner = asyncio.run(idx.reserve_folder(self.request, ROOT, slot, "other", previous="stale"))
        self.assertEqual(winner, "current")

    def test_only_a_creation_conflict_reuses_the_reserved_folder(self):
        self.enterContext(patch.object(drive.google, "access_token", return_value="test"))
        self.enterContext(patch.object(drive, "find_folder", return_value=None))
        new_id = self.enterContext(patch.object(drive, "new_id", return_value="folder"))
        remote = self.enterContext(patch.object(drive.http, "request"))
        remote.return_value = drive.http.HttpResponse(404, b"")
        with self.assertRaises(auth.HTTPException) as error:
            asyncio.run(drive.get_or_create_album(self.request, ["Camp"], "live:camp"))
        self.assertEqual(error.exception.status_code, 502)
        remote.side_effect = [
            drive.http.HttpResponse(404, b""),
            drive.http.HttpResponse(409, b""),
            drive.http.HttpResponse(200, b'{"parents":["test-folder"]}'),
        ]
        folder = asyncio.run(drive.get_or_create_album(self.request, ["Camp"], "live:camp"))
        self.assertEqual(folder, "folder")
        new_id.assert_awaited_once()

    def test_reserved_section_must_still_match_its_name_and_year(self):
        asyncio.run(idx.reserve_folder(self.request, ROOT, "path:year/Cubs", "section"))
        for name, parent in [("Scouts", "year"), ("Cubs", "other-year"), ("Cubs", "year")]:
            with (
                self.subTest(name=name, parent=parent),
                patch.object(drive, "find_folder", side_effect=[None, {"id": "year"}, None]),
                patch.object(drive, "new_id", return_value="album") as new_id,
                patch.object(drive, "verify_folder", side_effect=[{"name": name, "parents": [parent]}, {}]),
                patch.object(
                    drive, "request_json", side_effect=[auth.HTTPException(409, "Conflict"), {"id": "album"}]
                ) as remote,
            ):
                album = drive.get_or_create_album(self.request, ["2026", "Cubs", "Camp"], "live:camp")
                if (name, parent) != ("Cubs", "year"):
                    with self.assertRaises(auth.HTTPException) as error:
                        asyncio.run(album)
                    self.assertEqual(error.exception.status_code, 409)
                    new_id.assert_not_awaited()
                    remote.assert_awaited_once()
                else:
                    folder = asyncio.run(album)
                    self.assertEqual(folder, "album")
                    self.assertEqual(remote.await_args_list[-1].args[3]["parents"], ["section"])

    def test_resumable_upload_requires_a_drive_location_instead_of_json(self):
        self.enterContext(patch.object(drive.google, "access_token", return_value="test"))
        remote = self.enterContext(patch.object(drive.http, "request"))
        url = "https://www.googleapis.com/upload/drive/v3/files?upload_id=example"
        remote.return_value = drive.http.HttpResponse(200, b"", url)
        self.assertEqual(
            asyncio.run(drive.start_resumable_upload(self.request, {"id": "file"}, "image/jpeg", 10, LOCAL)),
            url,
        )
        self.assertEqual(remote.await_args_list[-1].kwargs["headers"]["X-Upload-Content-Length"], "10")
        for location in (None, "https://[", "https://example.org/upload/drive/v3/files"):
            with self.subTest(location=location), self.assertRaises(auth.HTTPException) as error:
                remote.return_value = drive.http.HttpResponse(200, b"", location)
                asyncio.run(drive.start_resumable_upload(self.request, {}, "image/jpeg", 10, LOCAL))
            self.assertEqual(error.exception.status_code, 502)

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

    def test_expiry_removes_only_the_url_and_late_confirmation_clears_all_attempts(self):
        asyncio.run(idx.reserve_photo(self.request, ROOT, "hash", "file", "owner", size=10))
        expired = self.begin_upload("file")
        current = self.begin_upload("file")
        asyncio.run(idx.reserve_photo(self.request, ROOT, "other", "another-file", "owner", size=10))
        other = self.begin_upload("another-file")
        self.db.execute("UPDATE upload_attempts SET expires_at = 0 WHERE token = ?", (expired,))
        asyncio.run(idx.prepare_batch(self.request, ROOT))
        urls = dict(self.db.execute("SELECT token, upload_url FROM upload_attempts"))
        self.assertIsNone(urls[expired])
        self.assertEqual(urls[current], "https://example.test")

        asyncio.run(idx.confirm_upload(self.request, ROOT, "hash", "file", expired, 10, "folder"))
        self.assertEqual(self.db.execute("SELECT token FROM photo_activity").fetchone()[0], expired)
        remaining = self.db.execute("SELECT token FROM upload_attempts")
        self.assertEqual([row["token"] for row in remaining], [other])
        with self.assertRaises(auth.HTTPException) as error:
            self.begin_upload("file")
        self.assertEqual(error.exception.status_code, 409)

    def test_batch_destination_and_ticket_ownership(self):
        camp = Event(
            id="camp",
            title="Autumn camp",
            startsAt="2026-10-16T17:00:00Z",
            endsAt=None,
            sections=[{"id": "c", "name": "Cubs"}],
        )
        with (
            patch("src.hub.scoutworks.events_for", return_value=[camp]),
            patch("src.hub.drive.get_or_create_album", return_value="folder") as album,
            patch("src.hub.upload_index.reserve_numbers", return_value=7),
        ):
            response = self.client.post(
                "/api/uploads/batch?event_year=2026",
                json={"event_id": "camp", "photos": [{"name": "a.jpg", "size": 10}]},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(album.call_args.args[2], "live:camp")
            self.assertEqual(album.call_args.args[1], ["2026", "Cubs", "2026-10-16 Autumn camp"])
            ticket = response.json()["album"]
            data = auth.verify_token(ticket, CONFIG, "album")
            self.assertEqual(
                drive.upload_name(data, "IMG.JPG", 0, "roasting campfire marshmallows"),
                "2026-10-16_Autumn-camp_007_roasting-campfire-marshmallows.jpg",
            )
        for bad in [
            ticket + "x",
            album_ticket(sub="other"),
        ]:
            with patch("src.hub.drive.request_json") as remote:
                r = self.client.post(
                    "/api/uploads/start",
                    json={
                        "album": bad,
                        "index": 0,
                        "photo": {"name": "a.jpg", "size": 10},
                        "sha256": "a" * 64,
                    },
                )
                self.assertEqual(r.status_code, 403)
                remote.assert_not_awaited()

    def test_external_upload_access(self):
        sign_in(self.client, internal=False)
        photo = {"name": "a.jpg", "size": 10}
        batch = {"album": {"name": "Camp", "year": 2024, "sections": ["Cubs"]}, "photos": [photo, photo]}
        with (
            patch("src.hub.google.volunteer_member", return_value=True) as member,
            patch("src.hub.drive.get_or_create_album", return_value="folder"),
            patch("src.hub.upload_index.reserve_numbers", return_value=1),
        ):
            result = self.client.post("/api/uploads/batch", json=batch).json()
            album = result["album"]
            headers = {"X-Upload-Access": result["access"]}
            body = {"album": album, "index": 0, "photo": photo, "sha256": "a" * 64}
            with (
                patch("src.hub.drive.verify_folder"),
                patch("src.hub.drive.find_or_reserve_photo", return_value=({"parents": ["folder"]}, None)),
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
            member.return_value = False
            move = auth.sign_token({"sub": "leader", "root": ROOT}, CONFIG, "move", 900)
            with patch("src.hub.drive.get_or_create_album") as create:
                for action, payload in [
                    ("batch", batch),
                    ("resume", {"album": album}),
                    ("move", {"receipt": move}),
                ]:
                    self.assertEqual(
                        self.client.post("/api/uploads/" + action, json=payload, headers=headers).status_code,
                        403,
                    )
                member.side_effect = auth.HTTPException(502, "Unavailable")
                self.assertEqual(self.client.post("/api/uploads/batch", json=batch).status_code, 503)
                create.assert_not_awaited()

    def test_number_reservations_persist_and_do_not_overlap(self):
        asyncio.run(idx.reserve_folder(self.request, ROOT, "album:live:camp", "folder"))

        async def reserve(count):
            folder = await drive.get_or_create_album(self.request, ["Camp"], "live:camp")
            return await idx.reserve_numbers(self.request, ROOT, folder, count)

        async def reserve_both():
            return await asyncio.gather(reserve(3), reserve(2))

        meta = {"parents": [ROOT]}
        with patch("src.hub.drive.request_json", return_value=meta) as remote:
            self.assertEqual(asyncio.run(reserve_both()), [1, 4])
            self.assertEqual(remote.await_count, 2)
            meta["trashed"] = True
            with (
                patch.object(drive, "find_folder", return_value={"id": "folder"}),
                self.assertRaises(auth.HTTPException),
            ):
                asyncio.run(reserve(1))
        self.assertEqual(self.db.execute("SELECT next_number FROM counters").fetchone()[0], 6)

    def test_drive_suggestions_skip_moved_folders_and_follow_pages(self):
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
        with patch("src.hub.drive.request_json", side_effect=pages) as remote:
            found = asyncio.run(drive.dated_albums(self.request, CalendarDate(2024, 7, 1), exclude=set()))
        self.assertEqual(found, {"manual:key": ("album", ["Photos", "2024", "Cubs", "2024-07-01 Walk"])})
        self.assertIn("pageToken=next", remote.await_args_list[2].args[1])
        self.assertIn("parents,trashed,name", remote.await_args_list[-1].args[1])

    def test_drive_suggestions_stop_on_repeated_or_endless_pages(self):
        for tokens in (["a", "b", "a"], [str(i) for i in range(drive.MAX_ALBUM_PAGES)]):
            pages = [{"files": [], "nextPageToken": token} for token in tokens]
            with (
                self.subTest(tokens=tokens),
                patch("src.hub.drive.request_json", side_effect=pages) as remote,
            ):
                with self.assertRaises(auth.HTTPException) as error:
                    asyncio.run(drive.dated_albums(self.request, CalendarDate(2024, 7, 1), exclude=set()))
                self.assertEqual(error.exception.status_code, 503)
                self.assertEqual(remote.await_count, len(tokens))

    def test_suggested_album_reuses_signed_folder_and_deduplicates_events(self):
        event = Event(id="camp", title="Camp", startsAt="2024-06-30T23:30:00Z", endsAt=None, sections=[])
        folders = [
            {
                "id": "linked",
                "name": "2024-07-01 Camp",
                "parents": ["other"],
                "appProperties": {"album": "live:camp"},
            },
            {
                "id": "folder",
                "name": "2024-07-01 Hike",
                "parents": ["section"],
                "appProperties": {"album": "manual:abc"},
            },
        ]
        with (
            patch("src.hub.scoutworks.events_for", return_value=[event]),
            patch("src.hub.drive.request_json", return_value={"files": folders}),
            patch("src.hub.drive.verify_folder", return_value={"name": "Cubs and Scouts"}) as check,
        ):
            result = self.client.get("/api/album-matches?day=2024-07-01").json()
        check.assert_awaited_once()
        self.assertEqual(check.await_args_list[0].args[1], "section")
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual(result["matches"][0]["id"], "camp")
        match = result["matches"][1]
        self.assertEqual(match["title"], "Hike")
        self.assertEqual(match["sections"], ["Cubs", "Scouts"])
        body = {"existing": match["existing"], "photos": [{"name": "a.jpg", "size": 10}]}
        with (
            patch("src.hub.drive.get_or_create_album") as create,
            patch("src.hub.drive.verify_folder", return_value={}),
            patch("src.hub.upload_index.reserve_numbers", return_value=8) as reserve,
        ):
            upload = self.client.post("/api/uploads/batch", json=body).json()
            claims = auth.verify_token(upload["album"], CONFIG, "album")
            assert claims is not None
            self.assertEqual(claims["prefix"], "2024-07-01_Hike")
            self.assertEqual(reserve.call_args.args[2], "folder")
            self.assertEqual(
                self.client.post("/api/uploads/batch", json={**body, "existing": "folder"}).status_code, 403
            )
            self.assertEqual(reserve.await_count, 1)
            create.assert_not_awaited()

    def test_album_links_reuse_normalised_details_and_require_access(self):
        url = "/api/album-links"
        with patch("src.hub.drive.request_json") as remote:
            for day in [None, "2024-02-29"]:
                album = {"name": " Walk ", "sections": ["Scouts", "Cubs"], "year": 2024, "date": day}
                link = self.client.post(url, json=album).json()["id"]
                self.assertRegex(link, r"^[a-f0-9]{32}$")
                album["name"] = "Walk"
                album["sections"] = ["Cubs", "Scouts"]
                self.assertEqual(self.client.post(url, json=album).json()["id"], link)
                self.assertEqual(self.client.get(url + "/" + link).json(), album)
            remote.assert_not_called()
        with patch.object(group, "album_sections", ("Cubs",)):
            self.assertEqual(self.client.get(url + "/" + link).status_code, 410)
        self.assertEqual(self.db.execute("SELECT count(*) FROM album_links").fetchone()[0], 2)
        self.assertEqual(self.client.post(url, json={**album, "year": 2100, "date": None}).status_code, 422)
        self.assertEqual(self.client.get(url + "/" + "0" * 32).status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(url + "/" + link).status_code, 401)
        self.assertEqual(self.client.post(url, json=album).status_code, 401)

    def test_named_album_upload_ticket_uses_known_date_or_year(self):
        for date, prefix in [(None, "1995_Woodland-walk"), ("1995-06-01", "1995-06-01_Woodland-walk")]:
            with (
                self.subTest(date=date),
                patch("src.hub.drive.get_or_create_album", return_value="folder"),
                patch("src.hub.upload_index.reserve_numbers", return_value=1),
            ):
                response = self.client.post(
                    "/api/uploads/batch",
                    json={
                        "album": {
                            "name": "Woodland walk",
                            "sections": ["Scouts"],
                            "year": 1995,
                            "date": date,
                        },
                        "photos": [{"name": "a.jpg", "size": 10}],
                    },
                )
                self.assertEqual(response.status_code, 200)
                data = auth.verify_token(response.json()["album"], CONFIG, "album")
                self.assertEqual(drive.upload_name(data, "a.jpg", 0, ""), prefix + "_001.jpg")

    def test_filename_validation(self):
        data = {"prefix": "2026-10-16_Camp", "first": 12, "count": 2}
        self.assertEqual(drive.upload_name(data, "IMG.PNG", 1, ""), "2026-10-16_Camp_013.png")
        self.assertEqual(
            drive.upload_name(data, "IMG.PNG", 0, "../Trees / & tents"), "2026-10-16_Camp_012_trees-tents.png"
        )
        ticket = auth.sign_token(
            {**data, "sub": "leader", "root": ROOT, "folder": "folder"}, CONFIG, "album", 600
        )
        with patch("src.hub.drive.request_json") as remote:
            body = {"album": ticket, "photo": {"name": "a.jpg", "size": 10}, "sha256": "a" * 64}
            for payload in (body, {**body, "index": 2}):
                response = self.client.post("/api/uploads/start", json=payload)
                self.assertEqual(response.status_code, 422)
            remote.assert_not_awaited()

    def test_verified_upload_queues_once_and_duplicate_never_calls_ai(self):
        album = album_ticket(first=7)
        body = {
            "album": album,
            "index": 0,
            "photo": {"name": "a.jpg", "size": 10},
            "sha256": "a" * 64,
            "preview": "preview",
        }
        self.enterContext(patch("src.hub.drive.verify_folder"))
        self.env.CLOUDFLARE_ACCOUNT_ID = "a" * 32
        self.env.CLOUDFLARE_AI_TOKEN = "secret"
        ai = self.enterContext(
            patch("src.hub.captions.suggest", side_effect=auth.HTTPException(429, "limit"))
        )
        with (
            patch("src.hub.drive.new_id", return_value="file"),
            patch(
                "src.hub.drive.start_resumable_upload",
                return_value="https://www.googleapis.com/upload/drive/v3/files",
            ) as remote,
        ):
            result = self.client.post("/api/uploads/start", json=body).json()
            self.assertTrue(result["pending_caption"])
            meta = remote.await_args_list[-1].args[1]

        def queued():
            return self.db.execute("SELECT * FROM caption_jobs").fetchall()

        self.assertFalse(queued())
        file = {
            **meta,
            "size": "10",
            "sha256Checksum": "a" * 64,
            "thumbnailLink": "https://lh3.googleusercontent.com/abc",
        }
        with patch("src.hub.drive.request_json", return_value=file):
            for _ in range(2):
                self.assertTrue(
                    self.client.post("/api/uploads/complete", json={"receipt": result["receipt"]}).json()[
                        "verified"
                    ]
                )
            self.assertEqual(len(queued()), 1)
            self.assertEqual(queued()[0]["name"], "Camp_007.jpg")
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(queued()[0]["failures"], 0)
            self.db.execute("UPDATE indexed_roots SET captions_paused_until = NULL")
            self.assertTrue(self.client.post("/api/uploads/start", json=body).json()["duplicate"])
            ai.assert_awaited_once()
        ai.side_effect = None
        ai.return_value = "building stick shelters"
        with (
            patch("src.hub.catchup.thumbnail", return_value=b"jpeg"),
            patch(
                "src.hub.drive.request_json",
                side_effect=[
                    file,
                    file,
                    {"id": "file", "name": "Camp_007_building-stick-shelters.jpg"},
                ],
            ) as remote,
        ):
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(
                remote.await_args_list[-1].args[2:],
                ("PATCH", {"name": "Camp_007_building-stick-shelters.jpg"}),
            )
            self.assertFalse(queued())
            self.assertEqual(self.db.execute("SELECT count(*) FROM photo_activity").fetchone()[0], 1)

    def test_catchup_skips_changed_photos_and_retries_missing_thumbnail(self):
        self.db.execute(
            "INSERT INTO photos (root_id, file_id, sha256) VALUES (?, ?, ?)", (ROOT, "file", "abc")
        )
        self.db.execute(
            "INSERT INTO caption_jobs (root_id, file_id, sha256, name) VALUES (?,?,?,?)",
            (ROOT, "file", "abc", "Camp_001.jpg"),
        )
        file = {"id": "file", "name": "Camp_001.jpg", "sha256Checksum": "abc", "parents": [ROOT]}
        self.env.CLOUDFLARE_ACCOUNT_ID = "a" * 32
        self.env.CLOUDFLARE_AI_TOKEN = "secret"
        with (
            patch("src.hub.drive.request_json", return_value=file) as remote,
            patch(
                "src.hub.catchup.thumbnail",
                side_effect=[OSError("timeout"), auth.HTTPException(502, "waiting")],
            ) as thumb,
        ):
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(
                self.db.execute("SELECT failures, due_at > unixepoch() FROM caption_jobs").fetchone()[:],
                (1, 1),
            )
            asyncio.run(catchup.run_one(self.request))
            self.db.execute("UPDATE caption_jobs SET due_at = 0")
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(self.db.execute("SELECT failures FROM caption_jobs").fetchone()[0], 2)
            self.db.execute("UPDATE caption_jobs SET due_at = 0")
            file["name"] = "Changed by admin.jpg"
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(thumb.await_count, 2)
            self.assertEqual(remote.await_count, 3)
            self.assertFalse(self.db.execute("SELECT * FROM caption_jobs").fetchall())

    def test_completion_requires_matching_size_hash_and_parent(self):
        asyncio.run(idx.reserve_photo(self.request, ROOT, "a" * 64, "file", "owner", size=10))
        token = self.begin_upload("file")
        receipt = auth.sign_token(
            {"sub": "leader", "root": ROOT, "folder": "folder", "id": "file", "size": 10, "sha256": "a" * 64},
            CONFIG,
            "upload",
            600,
        )
        good = {
            "id": "file",
            "size": "10",
            "sha256Checksum": "a" * 64,
            "parents": ["folder"],
            "trashed": False,
            "appProperties": {"uploadToken": token},
        }
        for changes, expected in [
            ({"appProperties": {}}, 409),
            ({"size": "11"}, 409),
            ({"sha256Checksum": "b" * 64}, 409),
            ({"parents": ["other"]}, 409),
            ({"trashed": True}, 409),
            ({}, 200),
        ]:
            with (
                self.subTest(changes=changes),
                patch("src.hub.drive.verify_folder"),
                patch("src.hub.drive.request_json", return_value={**good, **changes}),
            ):
                self.assertEqual(
                    self.client.post("/api/uploads/complete", json={"receipt": receipt}).status_code, expected
                )

    def test_audit_attributes_interrupted_transfer_to_original_account(self):
        ticket = album_ticket()
        body = {"album": ticket, "index": 0, "photo": {"name": "photo.jpg", "size": 10}, "sha256": "a" * 64}
        self.enterContext(patch("src.hub.drive.verify_folder"))
        url = "https://www.googleapis.com/upload/drive/v3/files?upload_id=example"
        with (
            patch("src.hub.drive.new_id", return_value="file"),
            patch("src.hub.drive.start_resumable_upload", return_value=url) as remote,
        ):
            response = self.client.post("/api/uploads/start", json=body)
            self.assertEqual(response.status_code, 200)
            meta = remote.await_args_list[-1].args[1]
            self.assertNotIn("@", str(meta))
        receipt = {"receipt": response.json()["receipt"]}
        file = {**meta, "size": "10", "sha256Checksum": "a" * 64}
        with patch("src.hub.drive.request_json", return_value={**file, "size": "9"}):
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 409)
        self.assertFalse(self.db.execute("SELECT * FROM photo_activity").fetchall())
        for properties in ({}, {"uploadToken": "unknown"}):
            with patch("src.hub.drive.request_json", return_value={**file, "appProperties": properties}):
                self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
                self.assertIsNotNone(self.db.execute("SELECT reservation_owner FROM photos").fetchone()[0])
        self.db.execute("UPDATE upload_attempts SET expires_at = 0")
        asyncio.run(idx.prepare_batch(self.request, ROOT))
        sign_in(self.client, sub="second", email="second@" + group.domain)
        body["album"] = album_ticket(sub="second")
        with patch("src.hub.drive.request_json", return_value=file):
            duplicate = self.client.post("/api/uploads/start", json=body)
            self.assertTrue(duplicate.json()["duplicate"])
            self.assertNotIn("@", duplicate.text)
            sign_in(self.client)
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 200)
        self.assertFalse(self.db.execute("SELECT * FROM upload_attempts").fetchall())
        self.assertEqual(self.client.post("/api/uploads/recover", json=receipt).status_code, 409)
        sign_in(self.client, sub="second", email="second@" + group.domain)
        move = auth.sign_token(
            {
                "sub": "second",
                "root": ROOT,
                "id": "file",
                "nonce": "move-token",
                "from": "folder",
                "folder": "new",
                "size": 10,
                "sha256": "a" * 64,
            },
            CONFIG,
            "move",
            900,
        )
        moved = {
            **file,
            "parents": ["new"],
            "appProperties": {"moveToken": "move-token"},
        }
        with patch("src.hub.drive.request_json", side_effect=[file, moved]):
            self.assertEqual(self.client.post("/api/uploads/move", json={"receipt": move}).status_code, 200)
        rows = self.db.execute("""SELECT p.sha256,a.file_id,a.email,a.previous_album_id,a.album_id,a.recorded_at>0
            FROM photo_activity a JOIN photos p ON p.root_id=a.root_id AND p.file_id=a.file_id ORDER BY a.rowid""")
        self.assertEqual(
            [tuple(row) for row in rows],
            [
                ("a" * 64, "file", "leader@" + group.domain, None, "folder", 1),
                ("a" * 64, "file", "second@" + group.domain, "folder", "new", 1),
            ],
        )

    def test_folder_search_checks_later_pages_before_deciding(self):
        first = {"files": [{"id": "one"}], "nextPageToken": "next"}
        with patch.object(drive, "request_json", side_effect=[first, {"files": []}]) as remote:
            self.assertEqual(asyncio.run(drive.find_folder(None, "test")), {"id": "one"})
            self.assertIn("pageToken=next", remote.await_args_list[1].args[1])
        with patch.object(drive, "request_json", side_effect=[first, {"files": [{"id": "two"}]}]):
            with self.assertRaises(auth.HTTPException) as error:
                asyncio.run(drive.find_folder(None, "test"))
            self.assertEqual(error.exception.status_code, 409)

    def test_batch_position_accepts_only_the_same_original(self):
        body = {
            "album": album_ticket(),
            "index": 0,
            "photo": {"name": "camp.jpg", "size": 10},
            "sha256": "a" * 64,
            "original_sha256": "b" * 64,
        }
        with (
            patch.object(drive, "verify_folder", return_value={"name": "Camp"}),
            patch.object(drive, "new_id", return_value="file"),
            patch.object(drive, "request_json", side_effect=auth.HTTPException(409)),
            patch.object(drive, "start_resumable_upload", return_value="https://example.test") as upload,
        ):
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 200)
            body["sha256"] = "c" * 64
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 200)
            body["original_sha256"] = "d" * 64
            body["sha256"] = "e" * 64
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
            self.assertEqual(upload.await_count, 2)

    def test_moved_folder_and_duplicate_album_are_rejected(self):
        with (
            patch("src.hub.drive.request_json", return_value={"parents": []}),
            self.assertRaises(auth.HTTPException),
        ):
            asyncio.run(drive.verify_folder(self.request, "moved"))
        with (
            patch(
                "src.hub.drive.request_json", AsyncMock(return_value={"files": [{"id": "a"}, {"id": "b"}]})
            ),
            self.assertRaises(auth.HTTPException),
        ):
            asyncio.run(drive.find_folder(None, "test"))

        with patch("src.hub.drive.request_json", return_value={"files": [], "incompleteSearch": True}):
            with self.assertRaises(auth.HTTPException) as error:
                asyncio.run(drive.find_folder(None, "test"))
            self.assertEqual(error.exception.status_code, 503)

    def test_recovery_requires_the_original_account_batch_and_pending_attempt(self):
        album = album_ticket()
        body = {"album": album, "index": 0, "photo": {"name": "photo.jpg", "size": 10}, "sha256": "a" * 64}
        url = "https://www.googleapis.com/upload/drive/v3/files?upload_id=secret"
        with (
            patch("src.hub.drive.verify_folder"),
            patch("src.hub.drive.new_id", return_value="file"),
            patch("src.hub.drive.start_resumable_upload", return_value=url),
        ):
            started = self.client.post("/api/uploads/start", json=body).json()
        receipt = started["receipt"]
        claims = auth.verify_token(receipt, CONFIG, "upload")
        assert claims is not None
        self.assertNotIn("url", claims)

        def recover(ticket=receipt, access=""):
            return self.client.post(
                "/api/uploads/recover", json={"receipt": ticket}, headers={"X-Upload-Access": access}
            )

        expected = {"url": url, "mime": "image/jpeg", "sha256": body["sha256"]}
        self.assertEqual(recover().json(), expected)
        self.assertEqual(recover(receipt + "x").status_code, 403)
        self.assertEqual(recover(auth.sign_token(claims, CONFIG, "upload", -1)).status_code, 403)
        sign_in(self.client, sub="other")
        self.assertEqual(recover().status_code, 403)
        sign_in(self.client, internal=False)
        self.assertEqual(recover().status_code, 403)
        self.assertEqual(
            recover(access=drive.upload_access(CONFIG, "another batch", "leader")).status_code, 403
        )
        self.assertEqual(recover(access=drive.upload_access(CONFIG, album, "leader")).json(), expected)
        sign_in(self.client)
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = "other-root"
        self.assertEqual(recover().status_code, 403)
        self.env.GOOGLE_DRIVE_PHOTO_ARCHIVE_ID = ROOT
        self.db.execute("UPDATE upload_attempts SET expires_at = 0")
        self.assertEqual(recover().status_code, 409)
        self.client.cookies.clear()
        self.assertEqual(recover().status_code, 401)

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
        remote = AsyncMock(return_value=file)
        with patch("src.hub.drive.verify_folder"), patch("src.hub.drive.request_json", remote):
            response = self.client.post(
                "/api/uploads/start",
                json={
                    "album": ticket,
                    "index": 0,
                    "photo": {"name": "renamed.jpg", "size": 10},
                    "sha256": "a" * 64,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertFalse(self.db.execute("SELECT * FROM photo_activity").fetchall())
        self.assertTrue(response.json()["verified"])
        self.assertNotIn("url", response.json())
        self.assertEqual(remote.await_count, 1)

    def test_recompressed_original_matches_stored_bytes_and_moves_by_stored_hash(self):
        original, stored = "a" * 64, "b" * 64
        asyncio.run(idx.reserve_photo(self.request, ROOT, stored, "file", "owner", original, 7))
        asyncio.run(
            idx.confirm_upload(self.request, ROOT, stored, "file", self.begin_upload("file", "old"), 7, "old")
        )
        file = {"id": "file", "size": "7", "sha256Checksum": stored, "parents": ["old"]}
        self.enterContext(patch("src.hub.drive.verify_folder", return_value={"name": "New"}))
        ticket = album_ticket("new")
        body = {
            "album": ticket,
            "index": 0,
            "photo": {"name": "copy.jpg", "size": 9},
            "sha256": "c" * 64,
            "original_sha256": original,
        }
        with patch("src.hub.drive.request_json", side_effect=[file, {"name": "Old"}]):
            response = self.client.post("/api/uploads/start", json=body)
        self.assertEqual(response.status_code, 409)
        move = auth.verify_token(response.json()["detail"]["move_ticket"], CONFIG, "move")
        assert move is not None
        self.assertEqual((move["size"], move["sha256"]), (7, stored))
        with patch("src.hub.drive.request_json", return_value={**file, "size": "9"}):
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
        self.assertEqual(self.db.execute("SELECT count(*) FROM photos").fetchone()[0], 1)

    def test_index_rechecks_drive_content_and_location(self):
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
                patch("src.hub.drive.request_json", return_value={**good, **changes}),
                self.assertRaises(auth.HTTPException),
            ):
                asyncio.run(drive.find_or_reserve_photo(self.request, "a" * 64, 10, "owner"))

    def test_photo_in_another_hub_album_is_rejected_without_creating_a_file(self):
        ticket = album_ticket()
        other = {"id": "other-file", "size": "10", "sha256Checksum": "a" * 64, "parents": ["other-album"]}
        other["imageMediaMetadata"] = {"time": "2026:10:16 14:32:00"}
        self.db.execute(
            "INSERT INTO photos (root_id, sha256, file_id) VALUES (?,?,?)", (ROOT, "a" * 64, "other-file")
        )
        remote = AsyncMock(
            side_effect=[
                other,
                {"name": "Summer camp", "appProperties": {"album": "live:summer"}},
            ]
        )
        with (
            patch("src.hub.drive.verify_folder", return_value={"name": "Autumn camp"}),
            patch("src.hub.drive.request_json", remote),
        ):
            result = self.client.post(
                "/api/uploads/start",
                json={
                    "album": ticket,
                    "index": 0,
                    "photo": {"name": "renamed.jpg", "size": 10},
                    "sha256": "a" * 64,
                },
            )
        self.assertEqual(result.status_code, 409)
        detail = result.json()["detail"]
        self.assertEqual(detail["code"], "different_album")
        self.assertEqual(detail["current_album"], "Summer camp")
        self.assertEqual(detail["target_album"], "Autumn camp")
        self.assertEqual(detail["taken_at"], "2026:10:16 14:32:00")
        claims = auth.verify_token(detail["move_ticket"], CONFIG, "move")
        assert claims is not None
        self.assertTrue(claims["nonce"])
        self.assertEqual(claims["from"], "other-album")
        self.assertEqual(claims["folder"], "folder")
        self.assertEqual(remote.await_count, 2)

    def test_claim_retries_keep_id_and_verified_rows_cannot_be_claimed(self):
        def claim(owner):
            return asyncio.run(idx.reserve_photo(self.request, ROOT, "hash", owner + "-id", owner, size=10))

        self.assertEqual(claim("a"), "a-id")
        self.assertIsNone(claim("b"))

        self.assertEqual(claim("a"), "a-id")
        self.db.execute("UPDATE photos SET expires_at = 0")
        self.assertEqual(claim("b"), "a-id")
        asyncio.run(
            idx.confirm_upload(
                self.request, ROOT, "hash", "a-id", self.begin_upload("a-id", owner="b"), 10, "folder"
            )
        )
        self.assertIsNone(claim("b"))

    def test_original_and_compressed_uploads_cannot_reserve_the_same_photo(self):
        self.assertTrue(asyncio.run(idx.reserve_photo(self.request, ROOT, "small", "file", "a", "original")))
        self.assertIsNone(asyncio.run(idx.reserve_photo(self.request, ROOT, "original", "other", "b")))
        self.assertTrue(asyncio.run(idx.reserve_photo(self.request, ROOT, "full", "third", "c")))
        self.assertIsNone(
            asyncio.run(idx.reserve_photo(self.request, ROOT, "compressed", "fourth", "d", "full"))
        )

    def test_failed_audit_write_preserves_reservation_for_retry(self):
        asyncio.run(idx.reserve_photo(self.request, ROOT, "hash", "file", "owner", size=10))
        token = self.begin_upload("file")
        self.db.execute("""
            CREATE TRIGGER fail_audit BEFORE INSERT ON photo_activity
            BEGIN SELECT RAISE(ABORT, 'audit failure'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            asyncio.run(idx.confirm_upload(self.request, ROOT, "hash", "file", token, 10, "folder"))
        self.assertEqual(self.db.execute("SELECT reservation_owner FROM photos").fetchone()[0], "owner")
        self.db.execute("DROP TRIGGER fail_audit")
        asyncio.run(idx.confirm_upload(self.request, ROOT, "hash", "file", token, 10, "folder"))
        self.assertEqual(self.db.execute("SELECT token FROM photo_activity").fetchone()[0], token)

    def test_retry_confirms_the_encoding_that_reached_drive(self):
        asyncio.run(idx.reserve_photo(self.request, ROOT, "first", "file", "a", "original", 10))
        token = self.begin_upload("file", owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        asyncio.run(idx.reserve_photo(self.request, ROOT, "second", "file", "b", "original", 8))
        second = self.begin_upload("file", owner="b")
        file = {
            "id": "file",
            "parents": ["folder"],
            "sha256Checksum": "first",
            "size": "10",
            "appProperties": {"uploadToken": token},
        }
        with patch.object(drive, "verify_folder"), patch.object(drive, "request_json") as remote:
            for changes in ({"size": "8"}, {"sha256Checksum": "second"}, {"parents": ["other"]}):
                remote.return_value = {**file, **changes}
                with self.subTest(changes=changes), self.assertRaises(auth.HTTPException):
                    asyncio.run(drive.find_or_reserve_photo(self.request, "second", 8, "c", "original"))
            remote.return_value = file
            result = asyncio.run(drive.find_or_reserve_photo(self.request, "second", 8, "c", "original"))
            self.assertEqual(result, (file, None))
        with self.assertRaises(auth.HTTPException):
            asyncio.run(idx.confirm_upload(self.request, ROOT, "second", "file", second, 8, "folder"))
        row = self.db.execute(
            "SELECT sha256, original_sha256, stored_size, upload_token FROM photos"
        ).fetchone()
        self.assertEqual(tuple(row), ("first", "original", 10, token))

    def test_confirmation_restores_the_winning_original_when_stored_bytes_match(self):
        asyncio.run(idx.reserve_photo(self.request, ROOT, "same", "file", "a", "original-a", 10))
        token = self.begin_upload("file", owner="a")
        self.db.execute("UPDATE photos SET expires_at = 0")
        asyncio.run(idx.reserve_photo(self.request, ROOT, "same", "file", "b", "original-b", 10))
        with self.assertRaises(auth.HTTPException):
            self.begin_upload("file", owner="a")
        asyncio.run(idx.confirm_upload(self.request, ROOT, "same", "file", token, 10, "folder"))
        self.assertEqual(self.db.execute("SELECT original_sha256 FROM photos").fetchone()[0], "original-a")

    def test_independent_connections_share_album_numbers_and_claims(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.sqlite"
            db = sqlite3.connect(path)
            for migration in sorted(Path("migrations").glob("*.sql")):
                db.executescript(migration.read_text())
            db.execute("INSERT INTO indexed_roots (root_id) VALUES (?)", (ROOT,))
            db.commit()
            db.close()
            barrier = Barrier(5)

            def upload(n):
                db = sqlite3.connect(path, isolation_level=None)
                db.execute("PRAGMA foreign_keys = ON")
                db.row_factory = sqlite3.Row
                try:
                    env = SimpleNamespace(**(vars(self.env) | {"UPLOADS": db}))
                    request = Request({"type": "http", "env": env})
                    barrier.wait(timeout=5)
                    folder = asyncio.run(idx.reserve_folder(request, ROOT, "album:camp", str(n)))
                    first = asyncio.run(idx.reserve_numbers(request, ROOT, folder, 3))
                    claim = asyncio.run(idx.reserve_photo(request, ROOT, "hash", str(n), str(n)))
                    return folder, first, bool(claim)
                finally:
                    db.close()

            with ThreadPoolExecutor(5) as pool:
                folders, starts, claims = zip(*pool.map(upload, range(5)))
            self.assertEqual(len(set(folders)), 1)
            self.assertEqual(sorted(starts), [1, 4, 7, 10, 13])
            self.assertEqual(sum(claims), 1)

    def test_move_checks_content_destination_and_is_safe_to_retry(self):
        self.db.execute(
            "INSERT INTO photos (root_id, file_id, sha256) VALUES (?, ?, ?)", (ROOT, "photo", "a" * 64)
        )
        data = {
            "sub": "leader",
            "root": ROOT,
            "id": "photo",
            "nonce": "move-token",
            "from": "old",
            "folder": "new",
            "size": 10,
            "sha256": "a" * 64,
        }
        ticket = auth.sign_token(data, CONFIG, "move", 900)
        original = {"id": "photo", "parents": ["old"], "size": "10", "sha256Checksum": "a" * 64}
        moved = {
            **original,
            "parents": ["new"],
            "appProperties": {"moveToken": data["nonce"]},
        }
        remote = AsyncMock(side_effect=[original, moved])
        with patch("src.hub.drive.verify_folder"), patch("src.hub.drive.request_json", remote):
            response = self.client.post("/api/uploads/move", json={"receipt": ticket})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["verified"])
        mutation = remote.await_args_list[1]
        self.assertEqual(mutation.args[2], "PATCH")
        self.assertEqual(mutation.args[3]["appProperties"], moved["appProperties"])
        self.assertIn("addParents=new", mutation.args[1])
        self.assertIn("removeParents=old", mutation.args[1])
        with (
            patch("src.hub.drive.verify_folder"),
            patch("src.hub.drive.request_json", return_value=moved) as remote,
        ):
            self.assertEqual(self.client.post("/api/uploads/move", json={"receipt": ticket}).status_code, 200)
            self.assertEqual(remote.await_count, 1)
        rows = self.db.execute(
            "SELECT file_id,email,previous_album_id,album_id FROM photo_activity"
        ).fetchall()
        self.assertEqual([tuple(r) for r in rows], [("photo", "leader@" + group.domain, "old", "new")])
        for changes in [
            {"parents": ["new"], "appProperties": {"moveToken": "another-move"}},
            {"parents": ["third"]},
            {"sha256Checksum": "b" * 64},
            {"size": "20"},
            {"trashed": True},
        ]:
            with (
                self.subTest(changes=changes),
                patch("src.hub.drive.verify_folder"),
                patch(
                    "src.hub.drive.request_json", AsyncMock(return_value={**original, **changes})
                ) as remote,
            ):
                self.assertEqual(
                    self.client.post("/api/uploads/move", json={"receipt": ticket}).status_code, 409
                )
                self.assertEqual(remote.await_count, 1)

    def test_move_rejects_bad_tickets_origin_and_outside_root(self):
        self.db.execute(
            "INSERT INTO photos (root_id, file_id, sha256) VALUES (?, ?, ?)", (ROOT, "photo", "a" * 64)
        )
        data = {
            "sub": "leader",
            "root": ROOT,
            "id": "photo",
            "nonce": "move-token",
            "from": "old",
            "folder": "new",
            "size": 10,
            "sha256": "a" * 64,
        }
        ticket = auth.sign_token(data, CONFIG, "move", 900)
        for bad in [
            ticket + "x",
            auth.sign_token({**data, "sub": "other"}, CONFIG, "move", 900),
            auth.sign_token(data, CONFIG, "move", -1),
            auth.sign_token(data, CONFIG, "upload", 900),
        ]:
            with patch("src.hub.drive.request_json") as remote:
                self.assertEqual(
                    self.client.post("/api/uploads/move", json={"receipt": bad}).status_code, 403
                )
                remote.assert_not_awaited()
        with patch("src.hub.drive.request_json") as remote:
            self.assertEqual(
                self.client.post(
                    "/api/uploads/move", json={"receipt": ticket}, headers={"Origin": "https://wrong.example"}
                ).status_code,
                403,
            )
            remote.assert_not_awaited()
        with (
            patch(
                "src.hub.drive.verify_folder",
                AsyncMock(side_effect=auth.HTTPException(409, "Moved outside root")),
            ),
            patch("src.hub.drive.request_json") as remote,
        ):
            self.assertEqual(self.client.post("/api/uploads/move", json={"receipt": ticket}).status_code, 409)
            remote.assert_not_awaited()
