import os
import re
import sqlite3
from contextlib import closing
from itertools import islice
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials
from requests import RequestException

from src.hub.google import TOKEN_URL
from src.hub.photos.drive import API

OUTPUT = Path(".local/photo-index")
PHOTOS_PER_FILE = 15_000
FOLDER = "application/vnd.google-apps.folder"


def get(session, path, params):
    response = session.get(API + "files" + path, params=params, timeout=60, allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError(f"Drive inventory failed (HTTP {response.status_code})")
    return response.json()


def list_photos(session, root, *, shared_drive=False):
    folders = [root]
    photos = []
    seen = set()
    for parent in folders:
        params = {
            "q": f"'{parent}' in parents and trashed=false",
            "pageSize": 1000,
            "fields": "nextPageToken,incompleteSearch,files(id,mimeType,sha256Checksum,appProperties)",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if shared_drive:
            params.update(corpora="drive", driveId=root, q="trashed=false")
        tokens = set()
        while True:
            page = get(session, "", params)
            if page.get("incompleteSearch"):
                raise RuntimeError("Drive search incomplete")
            for file in page["files"]:
                mime = file["mimeType"]
                if mime == FOLDER and not shared_drive:
                    folders.append(file["id"])
                if not mime.startswith("image/"):
                    continue
                digest = file.get("sha256Checksum")
                original = file.get("appProperties", {}).get("originalSha256")
                checksums = (digest,) if original is None else (digest, original)
                for checksum in checksums:
                    if not checksum or not re.fullmatch("[a-f0-9]{64}", checksum):
                        raise RuntimeError("Missing or invalid checksum on " + file["id"])
                    if checksum in seen:
                        raise RuntimeError("Duplicate checksum on " + file["id"])
                    seen.add(checksum)
                photos.append((file["id"], digest, original))
            token = page.get("nextPageToken")
            if not token:
                break
            if token in tokens:
                raise RuntimeError("Drive repeated a page token")
            tokens.add(token)
            params["pageToken"] = token
    return photos


def scan(session, root):
    if not re.fullmatch("[A-Za-z0-9_-]+", root):
        raise ValueError("Invalid GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    meta = get(session, "/" + root, {"supportsAllDrives": "true", "fields": "id,driveId,trashed,mimeType"})
    if meta["id"] != root or meta.get("trashed") or meta["mimeType"] != FOLDER:
        raise RuntimeError("Invalid Drive root")
    return list_photos(session, root, shared_drive=meta.get("driveId") == root)


def write_seed(root, photos):
    OUTPUT.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(":memory:")) as db, TemporaryDirectory(dir=OUTPUT.parent) as tmp:
        for migration in sorted(Path("migrations").glob("*.sql")):
            db.executescript(migration.read_text())
        db.executemany(
            "INSERT INTO photos (root_id, file_id, sha256, original_sha256) VALUES (?,?,?,?)",
            ((root, *photo) for photo in photos),
        )
        rows = (line for line in db.iterdump(filter="photos") if line.startswith("INSERT INTO"))
        total = len(photos)
        parts = max(1, ceil(total / PHOTOS_PER_FILE))
        for part in range(1, parts + 1):
            with (Path(tmp) / f"{part:03}.sql").open("w", encoding="utf8") as sql:
                for line in islice(rows, PHOTOS_PER_FILE):
                    print(line, file=sql)
                if part == parts:
                    (quoted_root,) = db.execute("SELECT quote(?)", (root,)).fetchone()
                    print(
                        "INSERT INTO indexed_roots (root_id) "
                        f"SELECT CASE WHEN count(*) = {total} THEN {quoted_root} END "
                        f"FROM photos WHERE root_id = {quoted_root};",
                        file=sql,
                    )
        Path(tmp).rename(OUTPUT)
    originals = sum(original is not None for _, _, original in photos)
    print(f"{total:,} photos, {originals:,} with an original checksum. SQL files saved to {OUTPUT}.")


def main():
    if OUTPUT.exists():
        raise SystemExit(f"Move {OUTPUT} before generating another index.")

    root = os.getenv("GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    email = os.getenv("GOOGLE_SERVICE_ACCOUNT_EMAIL")
    key = os.getenv("GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY")
    if not root or not email or not key:
        raise SystemExit("Set the photo archive ID, service account email and private key.")

    try:
        credentials = Credentials.from_service_account_info(
            {"client_email": email, "private_key": key, "token_uri": TOKEN_URL},
            scopes=["https://www.googleapis.com/auth/drive.metadata.readonly"],
        )
    except (ValueError, GoogleAuthError):
        raise SystemExit("Check the Google service account key.") from None

    try:
        with AuthorizedSession(credentials) as session:
            photos = scan(session, root)
    except (GoogleAuthError, RequestException):
        raise SystemExit("Drive inventory failed. Check the service account and connection.") from None
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
    write_seed(root, photos)


if __name__ == "__main__":
    main()
