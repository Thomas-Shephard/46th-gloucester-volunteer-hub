import hashlib
import json
import os
import re
import secrets
from datetime import date
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException

from . import auth, captions, google, http, upload_index
from .config import binding

API = "https://www.googleapis.com/drive/v3/"
FOLDER_URL = "https://drive.google.com/drive/folders/"
PHOTO_FIELDS = "id,size,sha256Checksum,parents,trashed,appProperties"
MIMES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
MAX_ALBUM_PAGES = 5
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


async def _send(request, url, method, data, headers=None) -> http.HttpResponse:
    token = await google.access_token(request, DRIVE_SCOPE)
    headers = {**(headers or {}), "Authorization": f"Bearer {token}"}
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data)
    try:
        response = await http.request(url, method=method, headers=headers, body=body, timeout=20)
    except OSError as exc:
        raise HTTPException(502, "Drive could not be reached. Please try again later.") from exc
    if response.status == 404 and method == "GET":
        raise HTTPException(
            409, "The file is missing or inaccessible in Drive. Check the file and its permissions."
        )
    if response.status == 409 and method != "GET":
        raise HTTPException(409, "Drive reported a conflict. Please try again.")
    if response.status not in (200, 201):
        raise HTTPException(
            502,
            "Drive rejected the request. Please try again later or ask a group admin to check folder permissions.",
        )
    return response


async def request_json(request, path, method="GET", data=None):
    response = await _send(request, API + path, method, data)
    try:
        result = json.loads(response.body)
        if isinstance(result, dict):
            return result
    except ValueError:
        pass
    raise HTTPException(502, "Drive returned an invalid response. Please try again later.")


async def folder_pages(request, params):
    tokens = set()
    for _ in range(MAX_ALBUM_PAGES):
        page = await request_json(request, "files?" + urlencode(params))
        if page.get("incompleteSearch"):
            break
        yield page["files"]
        token = page.get("nextPageToken")
        if not token:
            return
        if token in tokens:
            break
        tokens.add(token)
        params["pageToken"] = token
    raise HTTPException(503, "Drive couldn't finish searching for albums. Please try again later.")


async def find_folder(request, query):
    params = {
        "q": "trashed = false and mimeType = 'application/vnd.google-apps.folder' and " + query,
        "fields": "files(id),nextPageToken,incompleteSearch",
        "pageSize": 2,
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    found = None
    async for folders in folder_pages(request, params):
        for folder in folders:
            if found and found["id"] != folder["id"]:
                raise HTTPException(409, "Duplicate album folders found. Ask a group admin to check them.")
            found = folder
    return found


async def dated_albums(request, day: date, *, exclude):
    root_id = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    params = {
        "q": "trashed = false and mimeType = 'application/vnd.google-apps.folder' "
        f"and name contains '{day} ' and appProperties has {{ key='hubRoot' and value='{root_id}' }}",
        "fields": "files(id,name,parents,appProperties),nextPageToken,incompleteSearch",
        "pageSize": 1000,
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    albums = {}
    sections = {}
    while True:
        page = await request_json(request, "files?" + urlencode(params))
        if page.get("incompleteSearch"):
            raise HTTPException(503, "Drive search incomplete.")
        for item in page["files"]:
            key = item.get("appProperties", {}).get("album", "")
            if key in exclude or key in albums or not key.startswith(("manual:", "live:")):
                continue
            parents = item.get("parents")
            if not parents or parents[0] == root_id:
                continue
            parent = parents[0]
            if parent not in sections:
                try:
                    meta = await verify_folder(request, parent, fields="name")
                    sections[parent] = meta["name"]
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    sections[parent] = None
            section = sections[parent]
            if section is not None:
                albums[key] = (item["id"], ["Photos", str(day.year), section, item["name"]])
        if not page.get("nextPageToken"):
            return albums
        params["pageToken"] = page["nextPageToken"]


def escape_query_value(value):
    return value.replace("\\", "\\\\").replace("'", "\\'")


async def get_or_create_album(request, path, key):
    root_id = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    slot = "album:" + key
    cached = await upload_index.find_folder(request, root_id, slot)
    if cached:
        try:
            await verify_folder(request, cached)
            return cached
        except HTTPException as exc:
            if exc.status_code != 409:
                raise

    found = await find_folder(
        request,
        f"appProperties has {{ key='hubRoot' and value='{root_id}' }} "
        f"and appProperties has {{ key='album' and value='{escape_query_value(key)}' }}",
    )
    if found:
        folder = found["id"]
        await verify_folder(request, folder)
        reserved = await upload_index.reserve_folder(request, root_id, slot, folder, previous=cached)
        if reserved != folder:
            raise HTTPException(409, "The album changed. Please try again.")
        return folder

    parent = root_id
    for name in path[:-1]:
        child = await find_folder(request, f"'{parent}' in parents and name='{escape_query_value(name)}'")
        if child:
            parent = child["id"]
            continue

        folder_key = f"path:{parent}/{name}"
        folder = await upload_index.find_folder(request, root_id, folder_key)
        if not folder:
            folder = await upload_index.reserve_folder(request, root_id, folder_key, await new_id(request))
        await create_folder(request, folder, parent, name)
        parent = folder

    folder = cached or await upload_index.reserve_folder(request, root_id, slot, await new_id(request))
    await create_folder(
        request, folder, parent, path[-1], album_properties={"hubRoot": root_id, "album": key}
    )
    await verify_folder(request, folder)
    return folder


async def create_folder(request, folder, parent, name, *, album_properties=None):
    data = {
        "id": folder,
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [parent],
    }
    if album_properties:
        data["appProperties"] = album_properties
    try:
        await request_json(request, "files?supportsAllDrives=true&fields=id", "POST", data)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        # Albums can be renamed. Their caller checks the reserved ID and ancestry.
        if not album_properties:
            metadata = await verify_folder(request, folder, fields="name")
            if metadata.get("name") != name or metadata.get("parents") != [parent]:
                raise HTTPException(
                    409, "The folder was renamed or moved. Check the photo archive."
                ) from None


async def new_id(request):
    ids = await request_json(request, "files/generateIds?count=1&space=drive&type=files")
    return ids["ids"][0]


async def verify_folder(request, current, *, fields=""):
    # Only return the first folder's metadata after verifying its ancestry.
    root_id = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    folder = {}
    for depth in range(8):
        if current == root_id:
            return folder
        extra = "," + fields if fields and depth == 0 else ""
        meta = await request_json(
            request, f"files/{current}?supportsAllDrives=true&fields=parents,trashed{extra}"
        )
        if depth == 0:
            folder = meta
        if meta.get("trashed") or not meta.get("parents"):
            break
        current = meta["parents"][0]
    raise HTTPException(409, "This album is no longer in the photo archive.")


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
        file_id = await new_id(request)

    reserved = await upload_index.reserve_photo(request, root_id, digest, file_id, owner, original, size)
    if not reserved:
        raise HTTPException(409, "Another upload has this photo. Please try again shortly.")
    return None, reserved


async def verify_indexed_photo(request, root_id, row, digest, size):
    pending = row["reservation_owner"] is not None
    try:
        file = await request_json(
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
    await verify_folder(request, parent)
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


def validate_upload_url(location):
    try:
        parsed = urlsplit(location or "")
    except ValueError:
        parsed = None
    if (
        parsed is None
        or parsed.scheme != "https"
        or parsed.netloc != "www.googleapis.com"
        or parsed.path != "/upload/drive/v3/files"
    ):
        raise HTTPException(502, "Drive returned an unexpected upload address.")


async def start_resumable_upload(request, metadata, mime, size, origin):
    response = await _send(
        request,
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&supportsAllDrives=true&fields=id",
        "POST",
        metadata,
        {"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size), "Origin": origin},
    )
    validate_upload_url(response.location)
    return response.location


async def duplicate_photo(request, config, album_data, existing, target):
    if existing["parents"] == [album_data["folder"]]:
        return {"verified": True, "duplicate": True, "folder_url": FOLDER_URL + album_data["folder"]}
    source = existing["parents"][0]
    current = await request_json(request, f"files/{source}?supportsAllDrives=true&fields=name,appProperties")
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
            "current_url": FOLDER_URL + source,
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
    target = await verify_folder(request, album_data["folder"], fields="name")
    existing, file_id = await find_or_reserve_photo(
        request, body.sha256, photo.size, owner, body.original_sha256
    )
    if existing:
        return await duplicate_photo(request, config, album_data, existing, target)

    automatic = all(captions.settings(request))
    caption = await captions.describe(request, root_id, body.preview) if automatic and body.preview else None
    pending = automatic and not caption
    name = upload_name(album_data, photo.name, body.index, caption or "")
    mime = MIMES[os.path.splitext(photo.name)[1].lower()]
    token = secrets.token_hex(16)
    location = await start_resumable_upload(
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
        request,
        token,
        root_id,
        file_id,
        album_data["folder"],
        location,
        RECOVERY_SECONDS,
        name if pending else "",
        owner,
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
    return {"url": location, "receipt": receipt, "mime": mime, "name": name, "pending_caption": pending}


def matches_receipt(file, data):
    return (
        file.get("id") == data["id"]
        and not file.get("trashed")
        and file.get("size") == str(data["size"])
        and file.get("sha256Checksum") == data["sha256"]
    )


async def complete(request, receipt):
    _, data = read_ticket(request, receipt, "upload")
    await verify_folder(request, data["folder"])
    file = await request_json(request, f"files/{data['id']}?supportsAllDrives=true&fields={PHOTO_FIELDS}")
    token = file.get("appProperties", {}).get("uploadToken")
    if not matches_receipt(file, data) or file.get("parents") != [data["folder"]]:
        raise HTTPException(409, "Drive could not confirm the photo and album. Please try again.")
    await upload_index.confirm_upload(
        request, data["root"], data["sha256"], data["id"], token, data["size"], data["folder"]
    )
    return {"verified": True, "folder_url": FOLDER_URL + data["folder"]}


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
        await verify_folder(request, destination)
        await verify_folder(request, source)
        file = await request_json(request, url)
        if not matches_receipt(file, data):
            raise HTTPException(
                409, "The photo changed after you reviewed it. Check the album and try again."
            )

        if file.get("parents") == [source]:
            params = urlencode({"addParents": destination, "removeParents": source})
            file = await request_json(
                request, f"{url}&{params}", "PATCH", {"appProperties": {"moveToken": token}}
            )
            if not matches_receipt(file, data):
                raise HTTPException(409, "Drive could not confirm this move. Check the album.")

        if file.get("parents") != [destination] or file.get("appProperties", {}).get("moveToken") != token:
            raise HTTPException(409, "The photo has moved. Check its location before trying again.")
        await upload_index.record_move(request, root_id, file_id, source, destination, token)
        return {"verified": True, "folder_url": FOLDER_URL + destination}
