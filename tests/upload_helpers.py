import secrets
import sqlite3
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from fastapi import Request
from helpers import CONFIG, ENV, hub_client, sign_in

from src.hub.config import LOCAL
from src.hub.group import group
from src.hub.photos import upload_index

ROOT = "test-folder"


def initialise_index(db):
    for migration in sorted(Path("migrations").glob("*.sql")):
        db.executescript(migration.read_text())
    db.execute("INSERT INTO indexed_roots (root_id) VALUES (?)", (ROOT,))


async def sqlite_query(request, sql, *args):
    row = request.scope["env"].UPLOADS.execute(sql, args).fetchone()
    return dict(row) if row else None


def album_ticket(folder="folder", *, sub="leader"):
    return jwt.encode(
        {
            "kind": "album",
            "exp": int(time.time()) + 600,
            "sub": sub,
            "root": ROOT,
            "folder": folder,
            "prefix": "Camp",
            "first": 1,
            "count": 1,
        },
        CONFIG.session_secret,
        algorithm="HS256",
    )


class IndexTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.row_factory = sqlite3.Row
        initialise_index(self.db)
        self.enterContext(patch.object(upload_index, "query", sqlite_query))
        self.env = SimpleNamespace(GOOGLE_DRIVE_PHOTO_ARCHIVE_ID=ROOT, UPLOADS=self.db)
        self.request = Request({"type": "http", "env": self.env})

    async def begin_upload(self, file_id, sha256, size, folder="folder", owner="owner"):
        self.request.state.session = SimpleNamespace(user=SimpleNamespace(email="leader@example.org"))
        token = secrets.token_hex(16)
        await upload_index.record_attempt(self.request, token, ROOT, file_id, folder, "", owner, sha256, size)
        return token


class UploadTestCase(IndexTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(group, "founding_year", 1980))
        self.enterContext(patch.object(group, "album_sections", ("Cubs", "Scouts")))
        vars(self.env).update(
            ENV,
            GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY="configured",
            GOOGLE_SERVICE_ACCOUNT_EMAIL="test@example.org",
        )
        self.client = hub_client(self.env, headers={"Origin": LOCAL})
        sign_in(self.client)
