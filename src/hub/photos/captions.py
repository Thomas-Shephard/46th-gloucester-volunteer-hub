import base64
import re

from fastapi import HTTPException

from .. import google, http
from ..config import binding
from . import drive, upload_index
from .caption_language import ACTIVITY_PROMPT, PROMPT, filename_label

MODEL = "@cf/google/gemma-4-26b-a4b-it"
MAX_ATTEMPTS = 5


class DailyLimit(Exception):
    pass


class RetryCaption(Exception):
    pass


def enabled(request):
    return hasattr(request.scope["env"], "AI")


async def run_one(request):
    root = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    if not root or not enabled(request):
        return
    # Count the attempt before processing in case the Worker is interrupted.
    job = await upload_index.query(
        request,
        """
        UPDATE caption_jobs SET failures = failures + 1, due_at = unixepoch() + 600
        WHERE rowid = CASE WHEN NOT EXISTS (
            SELECT 1 FROM indexed_roots WHERE root_id = ?1 AND captions_paused_until > unixepoch()
        ) THEN (
            SELECT rowid FROM caption_jobs
            WHERE root_id = ?1 AND due_at <= unixepoch()
            ORDER BY due_at LIMIT 1
        ) END
        RETURNING file_id, sha256, name, due_at, failures, activity_only,
            (SELECT upload_album_id FROM photos
             WHERE root_id = ?1 AND file_id = caption_jobs.file_id) AS album
        """,
        root,
    )
    if not job:
        return

    claim = (root, job["file_id"], job["due_at"])
    attempt = job["failures"]
    try:
        if attempt <= MAX_ATTEMPTS:
            await rename(request, job)
    except RetryCaption:
        await upload_index.query(
            request,
            """UPDATE caption_jobs SET activity_only = 1, failures = 0, due_at = unixepoch()
               WHERE root_id = ? AND file_id = ? AND due_at = ? RETURNING file_id""",
            *claim,
        )
        return
    except DailyLimit:
        await upload_index.query(
            request,
            """UPDATE indexed_roots SET captions_paused_until = unixepoch('now', 'start of day', '+1 day')
               WHERE root_id = ? RETURNING root_id""",
            root,
        )
        await upload_index.query(
            request,
            """UPDATE caption_jobs SET failures = failures - 1
               WHERE root_id = ? AND file_id = ? AND due_at = ? RETURNING file_id""",
            *claim,
        )
        return
    except (HTTPException, OSError):
        if attempt == 1:
            return  # The claim already delays the first retry by ten minutes.
        if attempt < MAX_ATTEMPTS:
            delay = 600 * 2 ** (attempt - 1)
            await upload_index.query(
                request,
                """UPDATE caption_jobs SET due_at = unixepoch() + ?
                   WHERE root_id = ? AND file_id = ? AND due_at = ? RETURNING file_id""",
                delay,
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
    image = await thumbnail(request, file.get("thumbnailLink"))
    prompt = ACTIVITY_PROMPT if job["activity_only"] else PROMPT
    label = await describe(request, image, prompt)
    if not label:
        if not job["activity_only"]:
            raise RetryCaption
        return

    await drive.verify_folder(request, job["album"])
    current = await drive.request_json(request, path)
    if not unchanged(current, job):
        return
    name = f"{job['name'].removesuffix('.jpg')}_{label}.jpg"
    saved = await drive.request_json(
        request, f"files/{job['file_id']}?supportsAllDrives=true&fields=id,name", "PATCH", {"name": name}
    )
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
    if not isinstance(url, str) or not re.fullmatch(r"https://lh[0-9]+\.googleusercontent\.com/.*", url):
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


async def describe(request, image, prompt):
    from pyodide.ffi import JsException

    uri = "data:image/jpeg;base64," + base64.b64encode(image).decode()
    content = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": uri}},
    ]
    inputs = {
        "messages": [{"role": "user", "content": content}],
        "temperature": 0,
        "max_completion_tokens": 64,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        response = await request.scope["env"].AI.run(MODEL, inputs, {"returnRawResponse": True})
        data = await response.json()
    except (JsException, ValueError) as exc:
        raise OSError("Workers AI unavailable.") from exc

    if not isinstance(data, dict):
        raise OSError("Invalid Workers AI response.")
    if response.status == 429:
        if str(data.get("internalCode")) == "3036":
            raise DailyLimit
        errors = data.get("errors")
        if isinstance(errors, list) and any(
            str(error.get("code")) == "3036" for error in errors if isinstance(error, dict)
        ):
            raise DailyLimit
    if response.status != 200:
        raise OSError("Workers AI unavailable.")
    match data:
        case {"choices": [{"message": {"content": str(text)}}, *_]}:
            return filename_label(text)
        case _:
            raise OSError("Invalid Workers AI response.")
