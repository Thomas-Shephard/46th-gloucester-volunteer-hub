import json
import re
from pathlib import Path
from urllib.parse import urlencode

from src.hub import drive, google, http

OUTPUT = Path(".local/drive-index.sql")


async def get(request, path, params):
    token = await google.access_token(request, "https://www.googleapis.com/auth/drive.metadata.readonly")
    url = drive.API + "files" + path + "?" + urlencode(params)
    response = await http.request(url, headers={"Authorization": "Bearer " + token}, timeout=60)
    if response.status != 200:
        raise RuntimeError(f"Drive inventory failed (HTTP {response.status})")
    return json.loads(response.body)


async def list_photos(request, root, *, shared_drive=False):
    folders = [root]
    photos = {}
    for parent in folders:
        params = {
            "q": f"'{parent}' in parents and trashed=false",
            "pageSize": 1000,
            "fields": "nextPageToken,incompleteSearch,files(id,mimeType,sha256Checksum)",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if shared_drive:
            params.update(corpora="drive", driveId=root, q="trashed=false")
        while True:
            page = await get(request, "", params)
            if page.get("incompleteSearch"):
                raise RuntimeError("Drive search incomplete")
            for file in page["files"]:
                if file["mimeType"] == "application/vnd.google-apps.folder":
                    if not shared_drive:
                        folders.append(file["id"])
                    continue
                digest = file.get("sha256Checksum")
                if not digest or digest in photos or not re.fullmatch("[a-f0-9]{64}", digest):
                    raise RuntimeError("Missing or duplicate Drive checksum. Review file " + file["id"])
                photos[digest] = file["id"]
            if not page.get("nextPageToken"):
                break
            params["pageToken"] = page["nextPageToken"]
    return photos


async def scan(request, root):
    if not re.fullmatch("[A-Za-z0-9_-]+", root):
        raise ValueError("Invalid GOOGLE_DRIVE_UPLOAD_ROOT_ID")
    meta = await get(
        request, "/" + root, {"supportsAllDrives": "true", "fields": "id,driveId,trashed,mimeType"}
    )
    if (
        meta["id"] != root
        or meta.get("trashed")
        or meta["mimeType"] != "application/vnd.google-apps.folder"
    ):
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
            "INSERT INTO photos(root,digest,id) VALUES (?,?,?)",
            ((root, digest, fid) for digest, fid in photos.items()),
        )
        db.execute("INSERT INTO indexed_roots VALUES (?)", (root,))
        with OUTPUT.open("w", encoding="utf8") as sql:
            for table in ("photos", "indexed_roots"):
                for line in db.iterdump(filter=table):
                    if line.startswith("INSERT INTO"):
                        print(line, file=sql)
    print(f"{len(photos)} checksums. Review {OUTPUT} before importing into a fresh database.")


if __name__ == "__main__":
    import subprocess

    subprocess.run(["uv", "run", "--locked", "pywrangler", "sync"], check=True)
    result = subprocess.run(["node", "tools/index_drive.cjs"], stdout=subprocess.PIPE, check=True)
    write_seed(**json.loads(result.stdout))
