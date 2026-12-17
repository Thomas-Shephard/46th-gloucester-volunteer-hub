"""Read the hub's configured Drive tree and emit a D1 seed for a new index."""

import asyncio
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
from fastapi import Request

from src import auth, drive

OUTPUT = Path(".local/drive-index.sql")


async def get(client, path, params):
    token = await auth.access_token(
        Request({"type": "http"}), "https://www.googleapis.com/auth/drive.metadata.readonly"
    )
    response = await client.get("files" + path, params=params, headers={"Authorization": "Bearer " + token})
    response.raise_for_status()
    return response.json()


async def inventory(client, root, *, shared_drive=False):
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
            page = await get(client, "", params)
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


async def main():
    if not os.environ.get("DRIVE_CREDENTIALS"):
        os.environ["DRIVE_CREDENTIALS"] = Path(".local/google-service-account.json").read_text(
            encoding="utf-8-sig"
        )
    root = os.environ["UPLOAD_ROOT_ID"]
    if not re.fullmatch("[A-Za-z0-9_-]+", root):
        raise ValueError("Invalid UPLOAD_ROOT_ID")
    async with httpx.AsyncClient(base_url=drive.API, timeout=60) as client:
        meta = await get(
            client, "/" + root, {"supportsAllDrives": "true", "fields": "id,driveId,trashed,mimeType"}
        )
        if (
            meta["id"] != root
            or meta.get("trashed")
            or meta["mimeType"] != "application/vnd.google-apps.folder"
        ):
            raise RuntimeError("Invalid Drive root")
        photos = await inventory(client, root, shared_drive=meta.get("driveId") == root)
    write_seed(root, photos)


def write_seed(root, photos):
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
    asyncio.run(main())
