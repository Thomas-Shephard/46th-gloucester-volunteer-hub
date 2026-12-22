import hashlib
import re
import secrets
from typing import Literal

from fastapi import HTTPException

from .. import auth, google
from ..config import binding
from . import drive, upload_index

PHOTO_FIELDS = "id,size,sha256Checksum,parents,trashed,appProperties"
INPUT_EXTENSIONS = (".jpg", ".jpeg", ".png", ".heic", ".heif")
TICKET_SECONDS = 24 * 60 * 60


def enabled(request):
    return bool(
        binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
        and binding(request, "GOOGLE_SERVICE_ACCOUNT_PRIVATE_KEY")
        and binding(request, "GOOGLE_SERVICE_ACCOUNT_EMAIL")
        and hasattr(request.scope["env"], "UPLOADS")
    )


def require(request):
    session: auth.Session = request.state.session
    assert session.user is not None
    if not enabled(request):
        raise HTTPException(503, "Uploads are not configured.")
    return session.config, session.user


def read_ticket(request, ticket, purpose):
    config, user = require(request)
    data = auth.verify_token(ticket, config, purpose)
    if (
        not data
        or data.get("sub") != user.sub
        or data.get("root") != binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    ):
        if purpose == "album_match":
            raise HTTPException(
                403, "Album selection is no longer valid. Select 'Change' and choose the event again."
            )
        raise HTTPException(403, "Upload session expired or belongs to another user. Start a new batch.")
    return config, data


async def check_membership(request):
    user: auth.User = request.state.session.user
    if user.internal:
        return
    try:
        allowed = await google.volunteer_member(request, user.sub)
    except HTTPException as exc:
        raise HTTPException(503, "We couldn't check your volunteer access. Please try again.") from exc
    if not allowed:
        raise HTTPException(403, "You no longer have access to upload photos. Please contact a group admin.")


def upload_access(config, album, subject):
    return auth.sign_token(
        {"batch": hashlib.sha256(album.encode()).hexdigest(), "sub": subject},
        config,
        "upload_access",
        1800,
    )


def check_upload_access(request, config, subject, batch):
    if request.state.session.user.internal:
        return
    access = auth.verify_token(request.headers.get("x-upload-access", ""), config, "upload_access")
    if not access or access["sub"] != subject or access["batch"] != batch:
        raise HTTPException(
            403,
            "Upload access expired. Retry to check access again.",
            headers={"X-Upload-Access": "expired"},
        )


async def find_or_reserve_photo(request, album, digest, size, owner, original=None) -> str | None:
    root_id = album["root"]
    row = await upload_index.find_photo(request, root_id, digest, original)
    if row:
        match = await resolve_indexed_photo(request, album, row, digest, size, original)
        if match == "duplicate":
            return None
        if match == "different":
            row = None
    file_id = row["file_id"] if row else await drive.new_id(request)

    reserved = await upload_index.reserve_photo(request, root_id, digest, file_id, owner, original, size=size)
    if reserved:
        return reserved

    if row and original and original != digest:
        other = await upload_index.find_photo(request, root_id, digest, original, exclude=row["file_id"])
        if other:
            match = await resolve_indexed_photo(request, album, other, digest, size, original)
            if match == "duplicate":
                return None
            if match == "missing":
                raise HTTPException(409, "Conflicting uploads. Ask a group admin to check this photo.")
    raise HTTPException(409, "Another upload has this photo. Please try again shortly.")


async def resolve_indexed_photo(
    request, album, row, digest, size, original
) -> Literal["duplicate", "missing", "different"]:
    pending = row["reservation_owner"] is not None
    try:
        file = await drive.request_json(
            request,
            f"files/{row['file_id']}?supportsAllDrives=true&fields={PHOTO_FIELDS}",
        )
    except HTTPException as exc:
        if pending and exc.status_code == 409:
            return "missing"
        raise

    checksum = file.get("sha256Checksum")
    if checksum == digest:
        expected_size = size
    elif pending:
        expected_size = None
    else:
        expected_size = row["stored_size"]

    if (
        file.get("id") != row["file_id"]
        or file.get("trashed")
        or not file.get("size")
        or not checksum
        or not file.get("parents")
        or (not pending and checksum != row["sha256"])
        or (expected_size is not None and file["size"] != str(expected_size))
    ):
        raise HTTPException(409, "The indexed photo changed in Drive. Check the archive before retrying.")
    parent = file["parents"][0]
    if parent != album["folder"]:
        await drive.verify_folder(request, parent)
    if pending:
        token = file.get("appProperties", {}).get("uploadToken")
        uploaded_original = await upload_index.confirm_upload(
            request, album["root"], checksum, file["id"], token, int(file["size"]), parent
        )
        if {checksum, uploaded_original}.isdisjoint({digest, original or digest}):
            return "different"
    return "duplicate"


def upload_name(album, index, caption):
    label = "-".join(re.findall(r"[a-z0-9]+", caption.lower()))
    prefix = f"{album['prefix']}_{album['first'] + index:03d}"
    return f"{prefix}_{label}.jpg" if label else f"{prefix}.jpg"


async def start_file(request, body):
    photo = body.photo
    config, album_data = read_ticket(request, body.album, "album")
    root_id = album_data["root"]
    batch = hashlib.sha256(body.album.encode()).hexdigest()
    check_upload_access(request, config, album_data["sub"], batch)
    if body.index >= album_data["count"]:
        raise HTTPException(422, "Photo is outside this batch.")
    if not photo.name.endswith(".jpg"):
        raise HTTPException(422, "The converted photo must have a .jpg extension.")
    owner = f"{batch}:{body.index}"
    await upload_index.claim_position(
        request, root_id, owner, body.original_sha256 or body.sha256, album_data["exp"]
    )
    await drive.verify_folder(request, album_data["folder"])
    file_id = await find_or_reserve_photo(
        request, album_data, body.sha256, photo.size, owner, body.original_sha256
    )
    if file_id is None:
        return {"verified": True, "duplicate": True}

    name = upload_name(album_data, body.index, "")
    token = secrets.token_hex(16)
    properties = {"uploadToken": token}
    if body.original_sha256 and body.original_sha256 != body.sha256:
        properties["originalSha256"] = body.original_sha256
    location = await drive.start_resumable_upload(
        request,
        {
            "id": file_id,
            "name": name,
            "parents": [album_data["folder"]],
            "appProperties": properties,
        },
        photo.size,
        config.app_origin,
    )
    await upload_index.record_attempt(
        request, token, root_id, file_id, album_data["folder"], "", owner, body.sha256, photo.size
    )
    receipt = auth.sign_token(
        {
            "sub": album_data["sub"],
            "root": root_id,
            "folder": album_data["folder"],
            "id": file_id,
            "size": photo.size,
            "sha256": body.sha256,
        },
        config,
        "upload",
        TICKET_SECONDS,
    )
    return {"url": location, "receipt": receipt, "name": name, "pending_caption": False}


async def complete(request, receipt):
    _, data = read_ticket(request, receipt, "upload")
    await drive.verify_folder(request, data["folder"])
    file = await drive.request_json(
        request, f"files/{data['id']}?supportsAllDrives=true&fields={PHOTO_FIELDS}"
    )
    token = file.get("appProperties", {}).get("uploadToken")
    if (
        file.get("id") != data["id"]
        or file.get("trashed")
        or file.get("size") != str(data["size"])
        or file.get("sha256Checksum") != data["sha256"]
        or file.get("parents") != [data["folder"]]
    ):
        raise HTTPException(409, "Drive could not confirm the photo and album. Please try again.")
    await upload_index.confirm_upload(
        request, data["root"], data["sha256"], data["id"], token, data["size"], data["folder"]
    )
    return {"verified": True}
