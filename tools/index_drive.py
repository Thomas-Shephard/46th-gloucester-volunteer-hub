import json
import re
from pathlib import Path
from urllib.parse import urlencode

from src.hub import google, http
from src.hub.photos import drive

OUTPUT = Path(".local/drive-index.sql")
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

    OUTPUT.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(":memory:")) as db:
        for migration in sorted(Path("migrations").glob("*.sql")):
            db.executescript(migration.read_text())
        db.executemany(
            "INSERT INTO photos (root_id, file_id, sha256, original_sha256) VALUES (?,?,?,?)",
            ((root, *photo) for photo in photos),
        )
        db.execute("INSERT INTO indexed_roots (root_id) VALUES (?)", (root,))
        temporary = OUTPUT.with_suffix(".tmp")
        with temporary.open("w", encoding="utf8") as sql:
            for table in ("photos", "indexed_roots"):
                for line in db.iterdump(filter=table):
                    if line.startswith("INSERT INTO"):
                        print(line, file=sql)
        temporary.replace(OUTPUT)
    print(f"{len(photos)} photos. Review {OUTPUT} before importing into a fresh database.")


if __name__ == "__main__":
    import subprocess

    subprocess.run(["uv", "run", "--locked", "pywrangler", "sync"], check=True)
    result = subprocess.run(["node", "tools/index_drive.cjs"], stdout=subprocess.PIPE, check=True)
    write_seed(**json.loads(result.stdout))
