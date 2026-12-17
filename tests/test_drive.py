import asyncio
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import Request
from test_auth import CONFIG, ENV, hub_client, sign_in

from src.hub import auth, catchup, drive, google
from src.hub.config import LOCAL
from src.hub.group import group
from src.hub import upload_index as idx
from tools import index_drive

ROOT = "test-folder"


async def sqlite_query(request, sql, *args):
    row = request.scope["env"].UPLOADS.execute(sql, args).fetchone()
    return dict(row) if row else None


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
                token.await_args.args[1], "https://www.googleapis.com/auth/drive.metadata.readonly"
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
        params = get.await_args.args[2]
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
            self.assertIn("'nested' in parents", get.await_args.args[2]["q"])
            self.db.execute("DELETE FROM indexed_roots")
            self.db.executescript(output.read_text())
            self.assertEqual(
                self.db.execute("SELECT root,digest,id FROM photos").fetchone()[:], (ROOT, "a" * 64, "photo")
            )
            self.assertEqual(self.db.execute("SELECT root FROM indexed_roots").fetchone()[0], ROOT)

    def test_renamed_event_reuses_album_without_creating_or_renaming_files(self):
        with (
            patch("src.hub.drive.find_folder", AsyncMock(return_value={"id": "existing"})) as find,
            patch("src.hub.drive.check_parent", AsyncMock()) as check,
            patch("src.hub.drive.call", AsyncMock()) as remote,
        ):
            result = asyncio.run(
                drive.album(self.request, ["2026", "Cubs", "2026-07-01 New title"], "live:stable-id")
            )
            self.assertEqual(result, "existing")
            self.assertIn("live:stable-id", find.call_args.args[1])
            check.assert_awaited_once_with(self.request, "existing")
            remote.assert_not_awaited()

    def setUp(self):
        self.enterContext(patch.object(group, "founding_year", 1980))
        self.enterContext(patch.object(group, "album_sections", ("Cubs", "Scouts")))
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        for migration in sorted(Path("migrations").glob("*.sql")):
            self.db.executescript(migration.read_text())
        self.db.execute("INSERT INTO indexed_roots VALUES (?)", (ROOT,))
        self.enterContext(patch.object(idx, "query", sqlite_query))
        self.env = SimpleNamespace(
            **ENV,
            GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY="configured",
            GOOGLE_SERVICE_ACCOUNT_EMAIL="test@example.org",
            GOOGLE_DRIVE_UPLOAD_ROOT_ID=ROOT,
            GOOGLE_DRIVE_ARCHIVE_ID="archive",
            UPLOADS=self.db,
        )
        self.request = Request({"type": "http", "env": self.env})
        self.client = hub_client(self.env, headers={"Origin": LOCAL})
        sign_in(self.client)

    def test_links_require_login_and_only_redirect_to_configured_services(self):
        self.env.GROUP_INCIDENT_FORM_ID = "group"
        self.env.ACTIVITY_NOTIFICATION_FORM_ID = "../bad"
        self.assertEqual(
            self.client.get("/api/links/incident", follow_redirects=False).headers["location"],
            "https://forms.gle/group",
        )
        self.assertEqual(self.client.get("/api/links/activity").status_code, 503)
        self.assertEqual(
            self.client.get("/api/links/archive", follow_redirects=False).headers["location"],
            drive.FOLDER_URL + "archive",
        )
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/links/archive").status_code, 401)

    def test_missing_database_disables_uploads(self):
        del self.env.UPLOADS
        self.assertFalse(self.client.get("/api/config").json()["uploads_enabled"])

    def test_archive_is_production_only(self):
        self.env.GOOGLE_DRIVE_UPLOAD_ROOT_ID = "archive"
        self.assertFalse(self.client.get("/api/config").json()["uploads_enabled"])
        self.env.APP_ORIGIN = group.production_origin
        self.assertTrue(self.client.get("/api/config").json()["uploads_enabled"])

    def test_uploads_require_auth_and_separate_test_root(self):
        self.assertTrue(self.client.get("/api/config").json()["uploads_enabled"])
        with patch.object(self.env, "APP_ORIGIN", group.production_origin):
            self.assertFalse(self.client.get("/api/config").json()["uploads_enabled"])
        self.client.cookies.clear()
        self.assertEqual(
            self.client.post(
                "/api/uploads/batch", json={"event_id": "camp", "photos": [{"name": "a.jpg", "size": 10}]}
            ).status_code,
            401,
        )

    def test_batch_destination_and_ticket_ownership(self):
        from src.hub.app import Event

        camp = Event(
            id="camp",
            title="Autumn camp",
            startsAt="2026-10-16T17:00:00Z",
            sections=[{"id": "c", "name": "Cubs"}],
        )
        with (
            patch("src.hub.app.events_for", return_value=[camp]),
            patch("src.hub.drive.album", return_value="folder") as album,
            patch("src.hub.drive.reserve_numbers", return_value=7),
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
            auth.sign_token(
                {"sub": "other", "root": ROOT, "folder": "folder", "prefix": "Camp", "first": 1, "count": 1},
                CONFIG,
                "album",
                600,
            ),
        ]:
            with patch("src.hub.drive.call", AsyncMock()) as remote:
                r = self.client.post(
                    "/api/uploads/start",
                    json={"album": bad, "photo": {"name": "a.jpg", "size": 10}, "sha256": "a" * 64},
                )
                self.assertEqual(r.status_code, 403)
                remote.assert_not_awaited()

    def test_external_upload_access(self):
        sign_in(self.client, internal=False)
        photo = {"name": "a.jpg", "size": 10}
        batch = {"album": {"name": "Camp", "year": 2024, "section": "Cubs"}, "photos": [photo, photo]}
        with (
            patch("src.hub.google.volunteer_member", return_value=True) as member,
            patch("src.hub.drive.album", return_value="folder"),
            patch("src.hub.drive.reserve_numbers", return_value=1),
        ):
            result = self.client.post("/api/uploads/batch", json=batch).json()
            album = result["album"]
            headers = {"X-Upload-Access": result["access"]}
            body = {"album": album, "photo": photo, "sha256": "a" * 64}
            with (
                patch("src.hub.drive.check_parent", AsyncMock()),
                patch("src.hub.drive.photo_slot", return_value=({"parents": ["folder"]}, None)),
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
            with patch("src.hub.drive.album") as create:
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
        async def reserve():
            return await asyncio.gather(*(drive.reserve_numbers(self.request, "folder", n) for n in [3, 2]))

        meta = {"parents": [ROOT], "appProperties": {"nextPhotoNumber": "7"}}
        with patch("src.hub.drive.call", return_value=(meta, None)) as remote:
            self.assertEqual(asyncio.run(reserve()), [7, 10])
            self.assertEqual(remote.await_count, 2)
            self.assertIn("parents,trashed,appProperties", remote.await_args.args[1])
            meta["trashed"] = True
            with self.assertRaises(auth.HTTPException):
                asyncio.run(drive.reserve_numbers(self.request, "folder", 1))
        self.assertEqual(self.db.execute("SELECT next_number FROM counters").fetchone()[0], 12)

    def test_drive_suggestions_skip_moved_folders_and_follow_pages(self):
        def folder(parent):
            return {
                "id": "album",
                "parents": [parent],
                "name": "2024-07-01 Walk",
                "appProperties": {"album": "manual:key"},
            }

        pages = [
            ({"files": [folder("outside")], "nextPageToken": "next"}, None),
            ({"parents": []}, None),
            ({"files": [folder("inside")]}, None),
            ({"name": "Cubs", "parents": [ROOT]}, None),
        ]
        with patch("src.hub.drive.call", side_effect=pages) as remote:
            found = asyncio.run(drive.dated_albums(self.request, "2024-07-01"))
        self.assertEqual(found, [("manual:key", "album", ["Photos", "2024", "Cubs", "2024-07-01 Walk"])])
        self.assertIn("pageToken=next", remote.await_args_list[2].args[1])
        self.assertIn("parents,trashed,name", remote.await_args.args[1])

    def test_drive_suggestions_stop_on_repeated_or_endless_pages(self):
        for tokens in (["a", "b", "a"], [str(i) for i in range(drive.MAX_ALBUM_PAGES)]):
            pages = [({"files": [], "nextPageToken": token}, None) for token in tokens]
            with self.subTest(tokens=tokens), patch("src.hub.drive.call", side_effect=pages) as remote:
                with self.assertRaises(auth.HTTPException) as error:
                    asyncio.run(drive.dated_albums(self.request, "2024-07-01"))
                self.assertEqual(error.exception.status_code, 503)
                self.assertEqual(remote.await_count, len(tokens))

    def test_suggested_album_reuses_signed_folder_and_deduplicates_events(self):
        from src.hub.app import Event

        event = Event(id="camp", title="Camp", startsAt="2024-06-30T23:30:00Z", sections=[])
        path = ["Photos", "2024", "Cubs and Scouts", "2024-07-01 Hike"]
        albums = [("manual:abc", "folder", path), ("live:camp", "linked", path)]
        with (
            patch("src.hub.app.events_for", AsyncMock(return_value=[event])),
            patch("src.hub.drive.dated_albums", AsyncMock(return_value=albums)),
        ):
            result = self.client.post("/api/album-matches?day=2024-07-01").json()
        self.assertEqual(len(result["matches"]), 2)
        self.assertEqual(result["matches"][0]["id"], "camp")
        match = result["matches"][1]
        self.assertEqual(match["sections"], ["Cubs", "Scouts"])
        body = {"existing": match["existing"], "photos": [{"name": "a.jpg", "size": 10}]}
        with (
            patch("src.hub.drive.album", AsyncMock()) as create,
            patch("src.hub.drive.reserve_numbers", AsyncMock(return_value=8)) as reserve,
        ):
            upload = self.client.post("/api/uploads/batch", json=body).json()
            self.assertEqual(auth.verify_token(upload["album"], CONFIG, "album")["prefix"], "2024-07-01_Hike")
            self.assertEqual(reserve.call_args.args[1], "folder")
            self.assertEqual(
                self.client.post("/api/uploads/batch", json={**body, "existing": "folder"}).status_code, 403
            )
            self.assertEqual(reserve.await_count, 1)
            create.assert_not_awaited()

    def test_album_links_reuse_normalised_details_and_require_access(self):
        url = "/api/album-links"
        with patch("src.hub.drive.call") as remote:
            for day in [None, "2024-02-29"]:
                album = dict(name="Walk", section="Scouts and Cubs", year=2024, date=day)
                link = self.client.post(url, json=album).json()["id"]
                self.assertRegex(link, r"^[a-f0-9]{32}$")
                album["section"] = "Cubs and Scouts"
                self.assertEqual(self.client.post(url, json=album).json()["id"], link)
                self.assertEqual(self.client.post(url + "/" + link).json(), album)
            remote.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM album_links").fetchone()[0], 2)
        self.assertEqual(self.client.post(url, json={**album, "year": 2100, "date": None}).status_code, 422)
        self.assertEqual(self.client.post(url + "/" + "0" * 32).status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.post(url + "/" + link).status_code, 401)
        self.assertEqual(self.client.post(url, json=album).status_code, 401)

    def test_named_album_upload_ticket_uses_known_date_or_year(self):
        for date, prefix in [(None, "1995_Woodland-walk"), ("1995-06-01", "1995-06-01_Woodland-walk")]:
            with (
                self.subTest(date=date),
                patch("src.hub.drive.album", AsyncMock(return_value="folder")),
                patch("src.hub.drive.reserve_numbers", AsyncMock(return_value=1)),
            ):
                response = self.client.post(
                    "/api/uploads/batch",
                    json={
                        "album": {"name": "Woodland walk", "section": "Scouts", "year": 1995, "date": date},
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
        ticket = auth.sign_token({**data, "sub": "leader", "root": ROOT, "folder": "folder"}, CONFIG, "album", 600)
        old = auth.sign_token({"sub": "leader", "root": ROOT, "folder": "folder"}, CONFIG, "album", 600)
        with patch("src.hub.drive.call") as remote:
            for album, status in [(ticket, 422), (old, 403)]:
                response = self.client.post(
                    "/api/uploads/start",
                    json={
                        "album": album,
                        "index": 2,
                        "photo": {"name": "a.jpg", "size": 10},
                        "sha256": "a" * 64,
                    },
                )
                self.assertEqual(response.status_code, status)
            remote.assert_not_awaited()

    def test_verified_upload_queues_once_and_duplicate_never_calls_ai(self):
        album = auth.sign_token(
            dict(sub="leader", root=ROOT, folder="folder", prefix="Camp", count=1, first=7),
            CONFIG,
            "album",
            600,
        )
        body = dict(album=album, photo={"name": "a.jpg", "size": 10}, sha256="a" * 64, preview="preview")
        self.enterContext(patch("src.hub.drive.check_parent", AsyncMock()))
        self.env.CLOUDFLARE_ACCOUNT_ID = "a" * 32
        self.env.CLOUDFLARE_AI_TOKEN = "secret"
        ai = self.enterContext(patch("src.hub.captions.suggest", side_effect=auth.HTTPException(429, "limit")))
        with (
            patch("src.hub.drive.new_id", return_value="file"),
            patch(
                "src.hub.drive.call", return_value=({}, "https://www.googleapis.com/upload/drive/v3/files")
            ) as remote,
        ):
            result = self.client.post("/api/uploads/start", json=body).json()
            self.assertTrue(result["pending_caption"])
            meta = remote.await_args.args[3]

        def queued():
            return self.db.execute("SELECT * FROM caption_jobs").fetchall()

        self.assertFalse(queued())
        file = {
            **meta,
            "size": "10",
            "sha256Checksum": "a" * 64,
            "thumbnailLink": "https://lh3.googleusercontent.com/abc",
        }
        with patch("src.hub.drive.call", return_value=(file, None)):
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
            self.db.execute("DELETE FROM caption_pause")
            self.assertTrue(self.client.post("/api/uploads/start", json=body).json()["duplicate"])
            ai.assert_awaited_once()
        ai.side_effect = None
        ai.return_value = "building stick shelters"
        with (
            patch("src.hub.catchup.thumbnail", return_value=b"jpeg"),
            patch(
                "src.hub.drive.call",
                side_effect=[
                    (file, None),
                    (file, None),
                    ({"id": "file", "name": "Camp_007_building-stick-shelters.jpg"}, None),
                ],
            ) as remote,
        ):
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(
                remote.await_args.args[2:], ("PATCH", {"name": "Camp_007_building-stick-shelters.jpg"})
            )
            self.assertFalse(queued())
            self.assertEqual(self.db.execute("SELECT count(*) FROM photo_activity").fetchone()[0], 1)

    def test_catchup_skips_changed_photos_and_retries_missing_thumbnail(self):
        self.db.execute(
            "INSERT INTO caption_jobs(root,file_id,digest,name) VALUES (?,?,?,?)",
            (ROOT, "file", "abc", "Camp_001.jpg"),
        )
        file = {"id": "file", "name": "Camp_001.jpg", "sha256Checksum": "abc", "parents": [ROOT]}
        self.env.CLOUDFLARE_ACCOUNT_ID = "a" * 32
        self.env.CLOUDFLARE_AI_TOKEN = "secret"
        with (
            patch("src.hub.drive.call", return_value=(file, None)) as remote,
            patch("src.hub.catchup.thumbnail", side_effect=[OSError("timeout"), auth.HTTPException(502, "waiting")]) as thumb,
        ):
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(
                self.db.execute("SELECT failures,due>unixepoch() FROM caption_jobs").fetchone()[:], (1, 1)
            )
            asyncio.run(catchup.run_one(self.request))
            self.db.execute("UPDATE caption_jobs SET due=0")
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(self.db.execute("SELECT failures FROM caption_jobs").fetchone()[0], 2)
            self.db.execute("UPDATE caption_jobs SET due=0")
            file["name"] = "Changed by admin.jpg"
            asyncio.run(catchup.run_one(self.request))
            self.assertEqual(thumb.await_count, 2)
            self.assertEqual(remote.await_count, 3)
            self.assertFalse(self.db.execute("SELECT * FROM caption_jobs").fetchall())

    def test_completion_requires_matching_size_hash_and_parent(self):
        self.db.execute("INSERT INTO photos(root,digest,id) VALUES (?,?,?)", (ROOT, "a" * 64, "file"))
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
        }
        for changes, expected in [
            ({}, 200),
            ({"size": "11"}, 409),
            ({"sha256Checksum": "b" * 64}, 409),
            ({"parents": ["other"]}, 409),
            ({"trashed": True}, 409),
        ]:
            with (
                self.subTest(changes=changes),
                patch("src.hub.drive.check_parent", AsyncMock()),
                patch("src.hub.drive.call", AsyncMock(return_value=({**good, **changes}, None))),
            ):
                self.assertEqual(
                    self.client.post("/api/uploads/complete", json={"receipt": receipt}).status_code, expected
                )

    def test_audit_attributes_interrupted_transfer_to_original_account(self):
        ticket = auth.sign_token(
            {"sub": "leader", "root": ROOT, "folder": "folder", "prefix": "Camp", "first": 1, "count": 1},
            CONFIG,
            "album",
            600,
        )
        body = {"album": ticket, "photo": {"name": "photo.jpg", "size": 10}, "sha256": "a" * 64}
        self.enterContext(patch("src.hub.drive.check_parent", AsyncMock()))
        url = "https://www.googleapis.com/upload/drive/v3/files?upload_id=example"
        with (
            patch("src.hub.drive.new_id", return_value="file"),
            patch("src.hub.drive.call", return_value=({}, url)) as remote,
        ):
            response = self.client.post("/api/uploads/start", json=body)
            self.assertEqual(response.status_code, 200)
            meta = remote.await_args.args[3]
            self.assertNotIn("@", str(meta))
        receipt = {"receipt": response.json()["receipt"]}
        file = {**meta, "size": "10", "sha256Checksum": "a" * 64}
        with patch("src.hub.drive.call", return_value=({**file, "size": "9"}, None)):
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 409)
        self.assertFalse(self.db.execute("SELECT * FROM photo_activity").fetchall())
        sign_in(self.client, sub="second", email="second@" + group.domain)
        body["album"] = auth.sign_token(
            {"sub": "second", "root": ROOT, "folder": "folder", "prefix": "Camp", "first": 1, "count": 1},
            CONFIG,
            "album",
            600,
        )
        with patch("src.hub.drive.call", return_value=(file, None)):
            duplicate = self.client.post("/api/uploads/start", json=body)
            self.assertTrue(duplicate.json()["duplicate"])
            self.assertNotIn("@", duplicate.text)
            sign_in(self.client)
            self.assertEqual(self.client.post("/api/uploads/complete", json=receipt).status_code, 200)
        self.assertFalse(self.db.execute("SELECT * FROM upload_attempts").fetchall())
        sign_in(self.client, sub="second", email="second@" + group.domain)
        move = auth.sign_token(
            {
                "sub": "second",
                "root": ROOT,
                "id": "file",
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
            "appProperties": {"moveToken": hashlib.sha256(move.encode()).hexdigest()},
        }
        with patch("src.hub.drive.call", side_effect=[(file, None), (moved, None)]):
            self.assertEqual(self.client.post("/api/uploads/move", json={"receipt": move}).status_code, 200)
        rows = self.db.execute("""SELECT p.digest,a.file_id,a.email,a.from_album,a.album,a.recorded_at>0
            FROM photo_activity a JOIN photos p ON p.root=a.root AND p.id=a.file_id ORDER BY a.rowid""")
        self.assertEqual(
            [tuple(row) for row in rows],
            [
                ("a" * 64, "file", "leader@" + group.domain, None, "folder", 1),
                ("a" * 64, "file", "second@" + group.domain, "folder", "new", 1),
            ],
        )

    def test_moved_folder_and_duplicate_album_are_rejected(self):
        with patch("src.hub.drive.call", AsyncMock(return_value=({"parents": []}, None))):
            with self.assertRaises(auth.HTTPException):
                asyncio.run(drive.check_parent(self.request, "moved"))
        with patch("src.hub.drive.call", AsyncMock(return_value=({"files": [{"id": "a"}, {"id": "b"}]}, None))):
            with self.assertRaises(auth.HTTPException):
                asyncio.run(drive.find_folder(None, "test"))

        with patch("src.hub.drive.call", return_value=({"files": [], "incompleteSearch": True}, None)):
            with self.assertRaises(auth.HTTPException) as error:
                asyncio.run(drive.find_folder(None, "test"))
            self.assertEqual(error.exception.status_code, 503)

    def test_encrypted_recovery_is_bound_to_user_and_expiry(self):
        import time
        receipt = auth.sign_token(
            {"sub": "leader", "root": ROOT, "folder": "folder", "id": "file", "size": 10, "sha256": "a" * 64},
            CONFIG,
            "upload",
            600,
        )
        session = {
            "url": "https://www.googleapis.com/upload/drive/v3/files?upload_id=secret",
            "receipt": receipt,
            "mime": "image/png",
        }
        data = {"sub": "leader", "root": ROOT, "exp": int(time.time()) + 600, "session": session}
        envelope = drive.encrypt_recovery(CONFIG, data)
        self.assertNotIn("upload_id", envelope)
        result = self.client.post("/api/uploads/recover", json={"recovery": envelope})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), session)
        sign_in(self.client, internal=False)
        self.assertEqual(
            self.client.post("/api/uploads/recover", json={"recovery": envelope}).status_code, 403
        )
        access = drive.upload_access(CONFIG, "album", "leader", "folder")
        self.assertEqual(
            self.client.post(
                "/api/uploads/recover", json={"recovery": envelope}, headers={"X-Upload-Access": access}
            ).json(),
            session,
        )
        sign_in(self.client)
        tampered = ("A" if envelope[0] != "A" else "B") + envelope[1:]
        self.assertEqual(
            self.client.post("/api/uploads/recover", json={"recovery": tampered}).status_code, 403
        )
        for changes in [{"sub": "other"}, {"exp": 1}, {"root": "other"}]:
            invalid = drive.encrypt_recovery(CONFIG, {**data, **changes})
            self.assertEqual(
                self.client.post("/api/uploads/recover", json={"recovery": invalid}).status_code, 403
            )
        self.client.cookies.clear()
        self.assertEqual(
            self.client.post("/api/uploads/recover", json={"recovery": envelope}).status_code, 401
        )

    def test_duplicate_uses_drive_checksum_and_never_starts_transfer(self):
        ticket = auth.sign_token(
            {"sub": "leader", "root": ROOT, "folder": "folder", "prefix": "Camp", "first": 1, "count": 1},
            CONFIG,
            "album",
            600,
        )
        file = {
            "id": "existing",
            "size": "10",
            "sha256Checksum": "a" * 64,
            "parents": ["folder"],
            "trashed": False,
        }
        self.db.execute("INSERT INTO photos(root,digest,id) VALUES (?,?,?)", (ROOT, "a" * 64, "existing"))
        remote = AsyncMock(return_value=(file, None))
        with patch("src.hub.drive.check_parent", AsyncMock()), patch("src.hub.drive.call", remote):
            response = self.client.post(
                "/api/uploads/start",
                json={"album": ticket, "photo": {"name": "renamed.jpg", "size": 10}, "sha256": "a" * 64},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertFalse(self.db.execute("SELECT * FROM photo_activity").fetchall())
        self.assertTrue(response.json()["verified"])
        self.assertNotIn("url", response.json())
        self.assertEqual(remote.await_count, 1)
        self.assertTrue(all(len(c.args) == 2 for c in remote.await_args_list))

    def test_recompressed_original_matches_stored_bytes_and_moves_by_stored_hash(self):
        original, stored = "a" * 64, "b" * 64
        asyncio.run(idx.claim(self.request, ROOT, stored, "file", "owner", original, 7))
        asyncio.run(idx.verified(self.request, ROOT, stored, "file"))
        file = {"id": "file", "size": "7", "sha256Checksum": stored, "parents": ["old"]}
        self.enterContext(patch("src.hub.drive.check_parent", return_value={"name": "New"}))
        ticket = auth.sign_token(
            {"sub": "leader", "root": ROOT, "folder": "new", "prefix": "Camp", "first": 1, "count": 1},
            CONFIG,
            "album",
            600,
        )
        body = {
            "album": ticket,
            "photo": {"name": "copy.jpg", "size": 9},
            "sha256": "c" * 64,
            "original_sha256": original,
        }
        with patch("src.hub.drive.call", side_effect=[(file, None), ({"name": "Old"}, None)]):
            response = self.client.post("/api/uploads/start", json=body)
        self.assertEqual(response.status_code, 409)
        move = auth.verify_token(response.json()["detail"]["move_ticket"], CONFIG, "move")
        self.assertEqual((move["size"], move["sha256"]), (7, stored))
        with patch("src.hub.drive.call", return_value=({**file, "size": "9"}, None)):
            self.assertEqual(self.client.post("/api/uploads/start", json=body).status_code, 409)
        self.assertEqual(self.db.execute("SELECT count(*) FROM photos").fetchone()[0], 1)

    def test_index_rechecks_drive_content_and_location(self):
        self.db.execute("INSERT INTO photos(root,digest,id) VALUES (?,?,?)", (ROOT, "a" * 64, "file"))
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
                patch("src.hub.drive.call", AsyncMock(return_value=({**good, **changes}, None))),
            ):
                with self.assertRaises(auth.HTTPException):
                    asyncio.run(drive.photo_slot(self.request, "a" * 64, 10, "owner"))

    def test_photo_in_another_hub_album_is_rejected_without_creating_a_file(self):
        ticket = auth.sign_token(
            {"sub": "leader", "root": ROOT, "folder": "folder", "prefix": "Camp", "first": 1, "count": 1},
            CONFIG,
            "album",
            600,
        )
        same = {"id": "same", "size": "10", "sha256Checksum": "a" * 64, "parents": ["folder"]}
        other = {**same, "id": "other-file", "parents": ["other-album"]}
        other["imageMediaMetadata"] = {"time": "2026:10:16 14:32:00"}
        self.db.execute("INSERT INTO photos(root,digest,id) VALUES (?,?,?)", (ROOT, "a" * 64, "other-file"))
        remote = AsyncMock(
            side_effect=[
                (other, None),
                ({"name": "Summer camp", "appProperties": {"album": "live:summer"}}, None),
            ]
        )
        with (
            patch("src.hub.drive.check_parent", return_value={"name": "Autumn camp"}),
            patch("src.hub.drive.call", remote),
        ):
            result = self.client.post(
                "/api/uploads/start",
                json={"album": ticket, "photo": {"name": "renamed.jpg", "size": 10}, "sha256": "a" * 64},
            )
        self.assertEqual(result.status_code, 409)
        detail = result.json()["detail"]
        self.assertEqual(detail["code"], "different_album")
        self.assertEqual(detail["current_album"], "Summer camp")
        self.assertEqual(detail["target_album"], "Autumn camp")
        self.assertEqual(detail["taken_at"], "2026:10:16 14:32:00")
        claims = auth.verify_token(detail["move_ticket"], CONFIG, "move")
        self.assertEqual(claims["from"], "other-album")
        self.assertEqual(claims["folder"], "folder")
        self.assertEqual(remote.await_count, 2)

    def test_claim_retries_keep_id_and_verified_rows_cannot_be_claimed(self):
        def claim(owner):
            return asyncio.run(idx.claim(self.request, ROOT, "hash", owner + "-id", owner))

        self.assertEqual(claim("a")["id"], "a-id")
        self.assertIsNone(claim("b"))

        self.assertEqual(claim("a")["id"], "a-id")
        self.db.execute("UPDATE photos SET expires=0")
        self.assertEqual(claim("b")["id"], "a-id")
        asyncio.run(idx.verified(self.request, ROOT, "hash", "a-id"))
        self.assertIsNone(claim("b"))

    def test_late_transfer_wins_after_a_different_encoding_reclaims_the_id(self):
        asyncio.run(idx.claim(self.request, ROOT, "first", "file", "a", "original", 10))
        self.db.execute("UPDATE photos SET expires=0")
        asyncio.run(idx.claim(self.request, ROOT, "second", "file", "b", "original", 8))
        asyncio.run(idx.verified(self.request, ROOT, "first", "file"))
        with self.assertRaises(auth.HTTPException):
            asyncio.run(idx.verified(self.request, ROOT, "second", "file"))
        rows = self.db.execute("SELECT digest,original_digest,owner,stored_size FROM photos")
        self.assertEqual([tuple(row) for row in rows], [("first", "original", None, None)])

    def test_independent_connections_share_album_numbers_and_claims(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "index.sqlite"
            db = sqlite3.connect(path)
            for migration in sorted(Path("migrations").glob("*.sql")):
                db.executescript(migration.read_text())
            db.close()
            barrier = Barrier(5)

            def upload(n):
                db = sqlite3.connect(path, isolation_level=None)
                db.row_factory = sqlite3.Row
                try:
                    env = SimpleNamespace(**(vars(self.env) | {"UPLOADS": db}))
                    request = Request({"type": "http", "env": env})
                    barrier.wait(timeout=5)
                    folder = asyncio.run(drive.folder_id(request, "album:camp", str(n)))
                    first = asyncio.run(idx.reserve_numbers(request, ROOT, folder, 1, 3))
                    claim = asyncio.run(idx.claim(request, ROOT, "hash", str(n), str(n)))
                    return folder, first, bool(claim)
                finally:
                    db.close()

            with ThreadPoolExecutor(5) as pool:
                folders, starts, claims = zip(*pool.map(upload, range(5)))
            self.assertEqual(len(set(folders)), 1)
            self.assertEqual(sorted(starts), [1, 4, 7, 10, 13])
            self.assertEqual(sum(claims), 1)

    def test_move_checks_content_destination_and_is_safe_to_retry(self):
        data = {
            "sub": "leader",
            "root": ROOT,
            "id": "photo",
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
            "appProperties": {"moveToken": hashlib.sha256(ticket.encode()).hexdigest()},
        }
        remote = AsyncMock(side_effect=[(original, None), (moved, None)])
        with patch("src.hub.drive.check_parent", AsyncMock()), patch("src.hub.drive.call", remote):
            response = self.client.post("/api/uploads/move", json={"receipt": ticket})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["verified"])
        mutation = remote.await_args_list[1]
        self.assertEqual(mutation.args[2], "PATCH")
        self.assertIn("addParents=new", mutation.args[1])
        self.assertIn("removeParents=old", mutation.args[1])
        with (
            patch("src.hub.drive.check_parent", AsyncMock()),
            patch("src.hub.drive.call", AsyncMock(return_value=(moved, None))) as remote,
        ):
            self.assertEqual(self.client.post("/api/uploads/move", json={"receipt": ticket}).status_code, 200)
            self.assertEqual(remote.await_count, 1)
        rows = self.db.execute("SELECT file_id,email,from_album,album FROM photo_activity").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("photo", "leader@" + group.domain, "old", "new")])
        for changes in [
            {"parents": ["third"]},
            {"sha256Checksum": "b" * 64},
            {"size": "20"},
            {"trashed": True},
        ]:
            with (
                self.subTest(changes=changes),
                patch("src.hub.drive.check_parent", AsyncMock()),
                patch("src.hub.drive.call", AsyncMock(return_value=({**original, **changes}, None))) as remote,
            ):
                self.assertEqual(
                    self.client.post("/api/uploads/move", json={"receipt": ticket}).status_code, 409
                )
                self.assertEqual(remote.await_count, 1)

    def test_move_rejects_bad_tickets_origin_and_outside_root(self):
        data = {
            "sub": "leader",
            "root": ROOT,
            "id": "photo",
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
            with patch("src.hub.drive.call", AsyncMock()) as remote:
                self.assertEqual(
                    self.client.post("/api/uploads/move", json={"receipt": bad}).status_code, 403
                )
                remote.assert_not_awaited()
        with patch("src.hub.drive.call", AsyncMock()) as remote:
            self.assertEqual(
                self.client.post(
                    "/api/uploads/move", json={"receipt": ticket}, headers={"Origin": "https://wrong.example"}
                ).status_code,
                403,
            )
            remote.assert_not_awaited()
        with (
            patch(
                "src.hub.drive.check_parent", AsyncMock(side_effect=auth.HTTPException(409, "Moved outside root"))
            ),
            patch("src.hub.drive.call", AsyncMock()) as remote,
        ):
            self.assertEqual(self.client.post("/api/uploads/move", json={"receipt": ticket}).status_code, 409)
            remote.assert_not_awaited()
