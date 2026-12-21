import hashlib
import os
import re
import secrets
from urllib.parse import urlencode

from fastapi import HTTPException

from .. import auth, google
from ..config import binding
from . import drive, upload_index

PHOTO_FIELDS = "id,size,sha256Checksum,parents,trashed,appProperties"
MIMES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
RECOVERY_SECONDS = 7 * 24 * 60 * 60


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
        raise HTTPException(403, "Upload access expired. Resume the upload to check access again.")


async def find_or_reserve_photo(request, digest, size, owner, original=None):
    root_id = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    row = await upload_index.find_photo(request, root_id, digest, original)
    if row:
        file = await verify_indexed_photo(request, root_id, row, digest, size)
        if file is not None:
            return file, None
        file_id = row["file_id"]
    else:
        file_id = await drive.new_id(request)

    reserved = await upload_index.reserve_photo(request, root_id, digest, file_id, owner, original, size)
    if not reserved:
        raise HTTPException(409, "Another upload has this photo. Please try again shortly.")
    return None, reserved


async def verify_indexed_photo(request, root_id, row, digest, size):
    pending = row["reservation_owner"] is not None
    try:
        file = await drive.request_json(
            request,
            f"files/{row['file_id']}?supportsAllDrives=true&fields={PHOTO_FIELDS},imageMediaMetadata/time",
        )
    except HTTPException as exc:
        if pending and exc.status_code == 409:
            return None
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
    await drive.verify_folder(request, parent)
    if pending:
        token = file.get("appProperties", {}).get("uploadToken")
        await upload_index.confirm_upload(
            request, root_id, checksum, file["id"], token, int(file["size"]), parent
        )
    return file


def upload_name(album, original, index, caption):
    label = "-".join(re.findall(r"[a-z0-9]+", caption.lower()))
    return (
        f"{album['prefix']}_{album['first'] + index:03d}"
        + (f"_{label}" if label else "")
        + os.path.splitext(original)[1].lower()
    )


async def duplicate_photo(request, config, album_data, existing, target):
    if existing["parents"] == [album_data["folder"]]:
        return {"verified": True, "duplicate": True, "folder_url": drive.FOLDER_URL + album_data["folder"]}
    source = existing["parents"][0]
    current = await drive.request_json(
        request, f"files/{source}?supportsAllDrives=true&fields=name,appProperties"
    )
    ticket = auth.sign_token(
        {
            "sub": album_data["sub"],
            "root": album_data["root"],
            "id": existing["id"],
            "nonce": secrets.token_hex(16),
            "from": source,
            "folder": album_data["folder"],
            "size": int(existing["size"]),
            "sha256": existing["sha256Checksum"],
        },
        config,
        "move",
        900,
    )
    raise HTTPException(
        409,
        {
            "code": "different_album",
            "message": "This photo already belongs to another album.",
            "current_album": current["name"],
            "current_key": current.get("appProperties", {}).get("album"),
            "target_album": target["name"],
            "taken_at": existing.get("imageMediaMetadata", {}).get("time"),
            "current_url": drive.FOLDER_URL + source,
            "move_ticket": ticket,
        },
    )


async def start_file(request, body):
    photo = body.photo
    config, album_data = read_ticket(request, body.album, "album")
    root_id = album_data["root"]
    batch = hashlib.sha256(body.album.encode()).hexdigest()
    check_upload_access(request, config, album_data["sub"], batch)
    if body.index >= album_data["count"]:
        raise HTTPException(422, "Photo is outside this batch.")
    owner = f"{batch}:{body.index}"
    await upload_index.claim_position(
        request, root_id, owner, body.original_sha256 or body.sha256, album_data["exp"]
    )
    target = await drive.verify_folder(request, album_data["folder"], fields="name")
    existing, file_id = await find_or_reserve_photo(
        request, body.sha256, photo.size, owner, body.original_sha256
    )
    if existing:
        return await duplicate_photo(request, config, album_data, existing, target)

    name = upload_name(album_data, photo.name, body.index, "")
    mime = MIMES[os.path.splitext(photo.name)[1].lower()]
    token = secrets.token_hex(16)
    location = await drive.start_resumable_upload(
        request,
        {
            "id": file_id,
            "name": name,
            "parents": [album_data["folder"]],
            "appProperties": {"uploadToken": token},
        },
        mime,
        photo.size,
        config.app_origin,
    )
    await upload_index.record_attempt(
        request, token, root_id, file_id, album_data["folder"], location, RECOVERY_SECONDS, "", owner
    )
    receipt = auth.sign_token(
        {
            "sub": album_data["sub"],
            "root": root_id,
            "folder": album_data["folder"],
            "id": file_id,
            "token": token,
            "batch": batch,
            "mime": mime,
            "size": photo.size,
            "sha256": body.sha256,
        },
        config,
        "upload",
        RECOVERY_SECONDS,
    )
    return {"url": location, "receipt": receipt, "mime": mime, "name": name, "pending_caption": False}


def matches_receipt(file, data):
    return (
        file.get("id") == data["id"]
        and not file.get("trashed")
        and file.get("size") == str(data["size"])
        and file.get("sha256Checksum") == data["sha256"]
    )


async def complete(request, receipt):
    _, data = read_ticket(request, receipt, "upload")
    await drive.verify_folder(request, data["folder"])
    file = await drive.request_json(
        request, f"files/{data['id']}?supportsAllDrives=true&fields={PHOTO_FIELDS}"
    )
    token = file.get("appProperties", {}).get("uploadToken")
    if not matches_receipt(file, data) or file.get("parents") != [data["folder"]]:
        raise HTTPException(409, "Drive could not confirm the photo and album. Please try again.")
    await upload_index.confirm_upload(
        request, data["root"], data["sha256"], data["id"], token, data["size"], data["folder"]
    )
    return {"verified": True, "folder_url": drive.FOLDER_URL + data["folder"]}


async def move_photo(request, ticket):
    _, data = read_ticket(request, ticket, "move")
    root_id = data["root"]
    await check_membership(request)
    file_id = data["id"]
    source = data["from"]
    destination = data["folder"]
    token = data["nonce"]
    url = f"files/{file_id}?supportsAllDrives=true&fields={PHOTO_FIELDS}"

    async with upload_index.lock_photo(request, root_id, file_id):
        await drive.verify_folder(request, destination)
        await drive.verify_folder(request, source)
        file = await drive.request_json(request, url)
        if not matches_receipt(file, data):
            raise HTTPException(
                409, "The photo changed after you reviewed it. Check the album and try again."
            )

        if file.get("parents") == [source]:
            params = urlencode({"addParents": destination, "removeParents": source})
            file = await drive.request_json(
                request, f"{url}&{params}", "PATCH", {"appProperties": {"moveToken": token}}
            )
            if not matches_receipt(file, data):
                raise HTTPException(409, "Drive could not confirm this move. Check the album.")

        if file.get("parents") != [destination] or file.get("appProperties", {}).get("moveToken") != token:
            raise HTTPException(409, "The photo has moved. Check its location before trying again.")
        await upload_index.record_move(request, root_id, file_id, source, destination, token)
        return {"verified": True, "folder_url": drive.FOLDER_URL + destination}
