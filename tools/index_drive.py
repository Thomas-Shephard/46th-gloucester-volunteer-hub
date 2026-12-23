import json
import re
from pathlib import Path
from urllib.parse import urlencode

from src.hub import google, http
from src.hub.photos import drive

OUTPUT = Path(".local/drive-index")
PHOTOS_PER_FILE = 15_000
FOLDER = "application/vnd.google-apps.folder"


async def get(request, path, params):
    token = await google.access_token(request, "https://www.googleapis.com/auth/drive.metadata.readonly")
    url = drive.API + "files" + path + "?" + urlencode(params)
    response = await http.request(url, headers={"Authorization": "Bearer " + token}, timeout=60)
    if response.status != 200:
        raise RuntimeError(f"Drive inventory failed (HTTP {response.status})")
    return json.loads(response.body)


async def list_photos(request, root, *, shared_drive=False):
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
            page = await get(request, "", params)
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


async def scan(request, root):
    if not re.fullmatch("[A-Za-z0-9_-]+", root):
        raise ValueError("Invalid GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    meta = await get(
        request, "/" + root, {"supportsAllDrives": "true", "fields": "id,driveId,trashed,mimeType"}
    )
    if meta["id"] != root or meta.get("trashed") or meta["mimeType"] != FOLDER:
        raise RuntimeError("Invalid Drive root")
    return await list_photos(request, root, shared_drive=meta.get("driveId") == root)


def write_seed(root, photos):
    import sqlite3
    from contextlib import closing
    from itertools import islice
    from math import ceil
    from tempfile import TemporaryDirectory

    OUTPUT.parent.mkdir(exist_ok=True)
    if OUTPUT.exists():
        raise FileExistsError(f"Move {OUTPUT} before generating another index.")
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
    print(f"{total} photos. Review the SQL files in {OUTPUT} and import them in order.")


if __name__ == "__main__":
    import subprocess

    subprocess.run(["uv", "run", "--locked", "pywrangler", "sync"], check=True)
    result = subprocess.run(["node", "tools/index_drive.cjs"], stdout=subprocess.PIPE, check=True)
    write_seed(**json.loads(result.stdout))
