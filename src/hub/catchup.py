import os
import re
from urllib.parse import urlsplit

from fastapi import HTTPException

from . import captions, drive, google, http
from . import upload_index as idx
from .config import binding


async def thumbnail(request, url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not re.fullmatch(r"lh[0-9]+\.googleusercontent\.com", parsed.netloc):
        raise HTTPException(502, "No trusted thumbnail available.")
    token = await google.access_token(request, drive.DRIVE_SCOPE)
    response = await http.request(url, headers={"Authorization": "Bearer " + token})
    if response.status != 200:
        raise HTTPException(502, "Drive thumbnail unavailable.")
    return response.body


async def rename(request, root, job):
    file_id = job["file_id"]
    path = (
        f"files/{file_id}?supportsAllDrives=true&fields=id,name,parents,trashed,sha256Checksum,thumbnailLink"
    )
    file = await drive.request_json(request, path)
    if (
        file.get("trashed")
        or file.get("id") != file_id
        or file.get("name") != job["name"]
        or file.get("sha256Checksum") != job["sha256"]
        or not file.get("parents")
    ):
        return
    await drive.verify_folder(request, file["parents"][0])
    image = await thumbnail(request, file.get("thumbnailLink", ""))
    caption = await captions.describe(request, root, image)
    if not caption:
        raise HTTPException(503, "Description unavailable.")
    stem, ext = os.path.splitext(job["name"])
    label = "-".join(re.findall(r"[a-z0-9]+", caption.lower()))
    name = f"{stem}_{label}{ext}"
    async with idx.lock_photo(request, root, file_id):
        current = await drive.request_json(request, path)
        if any(current.get(k) != file.get(k) for k in ("id", "name", "trashed", "sha256Checksum")):
            return
        if not current.get("parents"):
            return
        await drive.verify_folder(request, current["parents"][0])
        saved = await drive.request_json(
            request, f"files/{file_id}?supportsAllDrives=true&fields=id,name", "PATCH", {"name": name}
        )
        if saved.get("id") != file_id or saved.get("name") != name:
            raise HTTPException(502, "Drive did not confirm the rename.")


async def run_one(request):
    root = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    if not root or not all(captions.settings(request)):
        return
    job = await idx.query(
        request,
        """
        UPDATE caption_jobs SET due_at=unixepoch()+600 WHERE rowid=(
            SELECT rowid FROM caption_jobs WHERE root_id = ? AND due_at<=unixepoch()
            AND NOT EXISTS (SELECT 1 FROM indexed_roots WHERE root_id = ? AND captions_paused_until > unixepoch())
            ORDER BY due_at LIMIT 1
        ) RETURNING file_id,sha256,name
    """,
        root,
        root,
    )
    if not job:
        return
    try:
        await rename(request, root, job)
    except (HTTPException, OSError):
        await idx.query(
            request,
            """
            UPDATE caption_jobs SET failures=failures+1,
                due_at=unixepoch()+min(86400,600*(1<<min(failures,8)))
            WHERE root_id = ? AND file_id=? RETURNING file_id
        """,
            root,
            job["file_id"],
        )
        return
    await idx.query(
        request,
        "DELETE FROM caption_jobs WHERE root_id = ? AND file_id=? RETURNING file_id",
        root,
        job["file_id"],
    )
