import json
import re

from fastapi import HTTPException

from .. import google, http
from ..config import binding
from . import drive, upload_index
from .caption_language import PROMPT, filename_label

MODEL = "@cf/meta/llama-3.2-11b-vision-instruct"
MAX_ATTEMPTS = 5


def enabled(request):
    return bool(
        re.fullmatch(r"[a-f0-9]{32}", binding(request, "CLOUDFLARE_ACCOUNT_ID"))
        and binding(request, "CLOUDFLARE_AI_TOKEN")
    )


async def run_one(request):
    root = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    if not root or not enabled(request):
        return
    job = await upload_index.query(
        request,
        """
        UPDATE caption_jobs SET due_at = unixepoch() + 600
        WHERE rowid = (
            SELECT rowid FROM caption_jobs
            WHERE root_id = ?1 AND due_at <= unixepoch()
              AND NOT EXISTS (
                  SELECT 1 FROM indexed_roots WHERE root_id = ?1 AND captions_paused_until > unixepoch()
              )
            ORDER BY due_at LIMIT 1
        )
        RETURNING file_id, sha256, name, due_at, failures,
            (SELECT upload_album_id FROM photos
             WHERE root_id = ?1 AND file_id = caption_jobs.file_id) AS album
        """,
        root,
    )
    if not job:
        return

    claim = (root, job["file_id"], job["due_at"])
    try:
        await rename(request, job)
    except (HTTPException, OSError) as exc:
        if isinstance(exc, HTTPException) and exc.status_code == 429:
            await upload_index.query(
                request,
                """UPDATE indexed_roots SET captions_paused_until = unixepoch('now', 'start of day', '+1 day')
                   WHERE root_id = ? RETURNING root_id""",
                root,
            )
            return
        if job["failures"] + 1 < MAX_ATTEMPTS:
            await upload_index.query(
                request,
                """UPDATE caption_jobs SET failures = failures + 1, due_at = unixepoch() + (600 << failures)
                   WHERE root_id = ? AND file_id = ? AND due_at = ? RETURNING file_id""",
                *claim,
            )
            return
        print("Photo caption skipped after repeated failures.")
    await upload_index.query(
        request,
        "DELETE FROM caption_jobs WHERE root_id = ? AND file_id = ? AND due_at = ? RETURNING file_id",
        *claim,
    )


async def rename(request, job):
    path = f"files/{job['file_id']}?supportsAllDrives=true&fields=id,name,parents,trashed,sha256Checksum"
    file = await drive.request_json(request, path + ",thumbnailLink")
    if not unchanged(file, job):
        return
    await drive.verify_folder(request, job["album"])
    image = await thumbnail(request, file.get("thumbnailLink", ""))
    label = await describe(request, image)
    if not label:
        return

    current = await drive.request_json(request, path)
    if not unchanged(current, job):
        return
    await drive.verify_folder(request, job["album"])
    name = f"{job['name'].removesuffix('.jpg')}_{label}.jpg"
    saved = await drive.request_json(request, path, "PATCH", {"name": name})
    if saved.get("id") != job["file_id"] or saved.get("name") != name:
        raise HTTPException(502, "Drive did not confirm the rename.")


def unchanged(file, job):
    return (
        not file.get("trashed")
        and file.get("id") == job["file_id"]
        and file.get("name") == job["name"]
        and file.get("sha256Checksum") == job["sha256"]
        and file.get("parents") == [job["album"]]
    )


async def thumbnail(request, url):
    if not re.fullmatch(r"https://lh[0-9]+\.googleusercontent\.com/.*", url):
        raise HTTPException(502, "No trusted thumbnail available.")
    token = await google.access_token(request, drive.DRIVE_SCOPE)
    response = await http.request(url, headers={"Authorization": f"Bearer {token}"})
    if (
        response.status != 200
        or not response.body.startswith(b"\xff\xd8\xff")
        or len(response.body) > 150_000
    ):
        raise HTTPException(502, "Drive thumbnail unavailable.")
    return response.body


def image_payload(raw: bytes) -> str:
    from js import JSON, Array, Object, Uint8Array  # ty: ignore[import-not-found]
    from pyodide.ffi import to_js

    # Keep large pixel arrays out of the Python JSON encoder on Workers.
    payload = {"prompt": PROMPT, "max_tokens": 32, "temperature": 0}
    data = to_js(payload, dict_converter=Object.fromEntries)
    data.image = getattr(Array, "from")(Uint8Array.new(to_js(raw)))
    return JSON.stringify(data)


async def describe(request, image):
    account = binding(request, "CLOUDFLARE_ACCOUNT_ID")
    token = binding(request, "CLOUDFLARE_AI_TOKEN")
    response = await http.request(
        f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{MODEL}",
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        body=image_payload(image),
        timeout=20,
    )
    try:
        data = json.loads(response.body)
        if response.status == 429 and any(str(e["code"]) == "3036" for e in data["errors"]):
            raise HTTPException(429, "Daily description allowance exhausted.")
        if response.status == 200 and data["success"]:
            text = data["result"]["response"]
            if isinstance(text, str):
                return filename_label(text)
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "Invalid Workers AI response.") from exc
    raise HTTPException(503, "Workers AI unavailable.")
