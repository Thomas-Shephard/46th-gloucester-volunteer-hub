"""Process one verified upload per tick. No browser session or original photo needed."""

import os
import re
from urllib.parse import urlsplit

from fastapi import HTTPException

if __package__:
    from . import auth, captions, drive
    from . import upload_index as idx
else:
    import auth
    import captions
    import drive
    import upload_index as idx


async def thumbnail(request, url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not re.fullmatch(r"lh[0-9]+\.googleusercontent\.com", parsed.netloc):
        raise HTTPException(502, "No trusted thumbnail available.")
    from js import AbortSignal, fetch
    from pyodide.ffi import to_js

    token = await auth.access_token(request, drive.DRIVE_SCOPE)
    response = await fetch(
        url,
        headers=to_js({"Authorization": "Bearer " + token}),
        redirect="error",
        signal=AbortSignal.timeout(15000),
    )
    if not response.ok:
        raise HTTPException(502, "Drive thumbnail unavailable.")
    return bytes((await response.arrayBuffer()).to_py())


async def rename(request, job):
    file_id = job["file_id"]
    path = (
        f"files/{file_id}?supportsAllDrives=true&fields=id,name,parents,trashed,sha256Checksum,thumbnailLink"
    )
    file, _ = await drive.call(request, path)
    if (
        file.get("trashed")
        or file.get("id") != file_id
        or file.get("name") != job["name"]
        or file.get("sha256Checksum") != job["digest"]
        or not file.get("parents")
    ):
        return
    await drive.check_parent(request, file["parents"][0])
    image = await thumbnail(request, file.get("thumbnailLink", ""))
    caption = await captions.describe(request, drive.root(request), image)
    if not caption:
        raise HTTPException(503, "Description unavailable.")
    stem, ext = os.path.splitext(job["name"])
    label = "-".join(re.findall(r"[a-z0-9]+", caption.lower()))
    name = f"{stem}_{label}{ext}"
    async with idx.moving(request, drive.root(request), file_id):
        current, _ = await drive.call(request, path)
        if any(current.get(k) != file.get(k) for k in ("id", "name", "trashed", "sha256Checksum")):
            return
        if not current.get("parents"):
            return
        await drive.check_parent(request, current["parents"][0])
        saved, _ = await drive.call(
            request, f"files/{file_id}?supportsAllDrives=true&fields=id,name", "PATCH", {"name": name}
        )
        if saved.get("id") != file_id or saved.get("name") != name:
            raise HTTPException(502, "Drive did not confirm the rename.")


async def run_one(request):
    root = drive.root(request)
    if not root or not all(captions.settings(request)):
        return
    job = await idx.query(
        request,
        """
        UPDATE caption_jobs SET due=unixepoch()+600 WHERE rowid=(
            SELECT rowid FROM caption_jobs WHERE root=? AND due<=unixepoch()
            AND NOT EXISTS (SELECT 1 FROM caption_pause WHERE root=? AND until_time>unixepoch())
            ORDER BY due LIMIT 1
        ) RETURNING file_id,digest,name
    """,
        root,
        root,
    )
    if not job:
        return
    try:
        await rename(request, job)
    except HTTPException:
        await idx.query(
            request,
            """
            UPDATE caption_jobs SET failures=failures+1,
                due=unixepoch()+min(86400,600*(1<<min(failures,8)))
            WHERE root=? AND file_id=? RETURNING file_id
        """,
            root,
            job["file_id"],
        )
        return
    await idx.query(
        request, "DELETE FROM caption_jobs WHERE root=? AND file_id=? RETURNING file_id", root, job["file_id"]
    )
