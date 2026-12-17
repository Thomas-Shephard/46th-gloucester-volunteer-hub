"""Drive uploads scoped to the configured folder or shared drive."""

import base64
import hashlib
import json
import os
import re
import time
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException

if __package__:
    from . import auth, captions
    from . import upload_index as idx
else:
    import auth
    import captions
    import upload_index as idx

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
RECOVERY_SECONDS = 7 * 24 * 60 * 60


async def recovery_cipher(request, value, decrypt=False):
    config, _ = require(request)
    key = hashlib.sha256((config["SESSION_SECRET"] + ":upload-recovery-v1").encode()).digest()
    if decrypt:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        nonce, body = raw[:12], raw[12:]
    else:
        nonce, body = os.urandom(12), json.dumps(value).encode()
    if "env" in request.scope:
        from js import Object, crypto
        from pyodide.ffi import to_js

        operation = "decrypt" if decrypt else "encrypt"
        aes = await crypto.subtle.importKey("raw", to_js(key), "AES-GCM", False, to_js([operation]))
        algorithm = to_js({"name": "AES-GCM", "iv": to_js(nonce)}, dict_converter=Object.fromEntries)
        result = await getattr(crypto.subtle, operation)(algorithm, aes, to_js(body))
        result = bytes(result.to_py())
    else:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        result = AESGCM(key).decrypt(nonce, body, None) if decrypt else AESGCM(key).encrypt(nonce, body, None)
    return json.loads(result) if decrypt else auth.b64(nonce + result)


async def recover(request, envelope):
    _, user = require(request)
    try:
        data = await recovery_cipher(request, envelope, decrypt=True)
        if data["sub"] != user["sub"] or data["root"] != root(request) or data["exp"] <= time.time():
            raise ValueError("Expired or wrong account")
        config, receipt = read_ticket(request, data["session"]["receipt"], "upload")
    except Exception as exc:
        raise HTTPException(
            403,
            "Cannot recover this upload. Use the original account within seven days; check Drive before starting again.",
        ) from exc
    check_upload_access(request, config, receipt)
    return data["session"]


def root(request):
    target = auth.binding(request, "UPLOAD_ROOT_ID")
    archive = auth.binding(request, "ARCHIVE_DRIVE_ID")
    origin = auth.binding(request, "APP_ORIGIN")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", target):
        return ""
    if origin == auth.PRODUCTION and target == archive:
        return target
    if origin == auth.LOCAL and archive and target != archive:
        return target
    return ""


def enabled(request, config):
    return bool(
        config
        and root(request)
        and auth.binding(request, "DRIVE_CREDENTIALS")
        and auth.binding(request, "DRIVE_SERVICE_ACCOUNT")
        and ("env" in request.scope or hasattr(request.app.state, "upload_db"))
    )


def require(request):
    config = request.state.config
    if not enabled(request, config):
        raise HTTPException(503, "Uploads are not configured.")
    return config, request.state.user


async def call(request, path, method="GET", data=None, headers=None, upload=False):
    url = ("https://www.googleapis.com/upload/drive/v3/" if upload else API) + path
    headers = {"Authorization": "Bearer " + await auth.access_token(request, DRIVE_SCOPE), **(headers or {})}
    body = json.dumps(data) if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        if "env" in request.scope:
            from js import AbortSignal, fetch
            from pyodide.ffi import to_js

            options = {"method": method, "headers": to_js(headers), "signal": AbortSignal.timeout(20000)}
            if body is not None:
                options["body"] = body
            response = await fetch(url, **options)
            status, text, location = response.status, await response.text(), response.headers.get("location")
        else:
            import httpx

            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.request(method, url, headers=headers, content=body)
            status, text, location = response.status_code, response.text, response.headers.get("location")
    except Exception as exc:
        raise HTTPException(502, "Drive could not be reached. Retry this file.") from exc
    if status == 409:
        raise HTTPException(409, "Drive already has this item. Retry to verify it.")
    if status == 404:
        raise HTTPException(409, "File is not yet available in Drive. Retry verification.")
    if status not in (200, 201):
        raise HTTPException(
            502, "Drive rejected the request. Retry later or check the app's folder permissions."
        )
    return (json.loads(text) if text else {}), location


async def find_folder(request, query):
    result, _ = await call(
        request,
        "files?"
        + urlencode(
            {
                "q": "trashed = false and mimeType = 'application/vnd.google-apps.folder' and " + query,
                "fields": "files(id),nextPageToken,incompleteSearch",
                "pageSize": 2,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
        ),
    )
    if result.get("incompleteSearch"):
        raise HTTPException(503, "Drive search incomplete.")
    if len(result["files"]) > 1 or result.get("nextPageToken"):
        raise HTTPException(409, "Duplicate album folders found. Ask an administrator to check them.")
    return next(iter(result["files"]), None)


async def dated_albums(request, day):
    root_id = root(request)
    params = {
        "q": "trashed = false and mimeType = 'application/vnd.google-apps.folder' "
        f"and name contains '{day} ' and appProperties has {{ key='hubRoot' and value='{root_id}' }}",
        "fields": "files(id,name,parents,appProperties),nextPageToken,incompleteSearch",
        "pageSize": 1000,
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    albums = []
    sections = {}
    while True:
        page, _ = await call(request, "files?" + urlencode(params))
        if page.get("incompleteSearch"):
            raise HTTPException(503, "Drive search incomplete.")
        for item in page["files"]:
            key = item.get("appProperties", {}).get("album", "")
            if (
                not key
                or not item["name"].startswith(day + " ")
                or not item.get("parents")
                or item["parents"] == [root_id]
            ):
                continue
            parent = item["parents"][0]
            if parent not in sections:
                try:
                    meta = await check_parent(request, parent, fields="name")
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    continue
                sections[parent] = meta["name"]
            albums.append((key, item["id"], ["Photos", day[:4], sections[parent], item["name"]]))
        if not page.get("nextPageToken"):
            return albums
        params["pageToken"] = page["nextPageToken"]


async def album(request, path, key):
    root_id = root(request)

    # Only server-derived keys and names reach this function.
    def quote(value):
        return value.replace("\\", "\\\\").replace("'", "\\'")

    slot = "album:" + key
    cached = await idx.query(request, "SELECT id FROM folders WHERE root=? AND slot=?", root_id, slot)
    if cached:
        # A reservation can outlive an interrupted folder creation.
        try:
            await check_parent(request, cached["id"])
            return cached["id"]
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
    found = await find_folder(
        request,
        f"appProperties has {{ key='hubRoot' and value='{root_id}' }} and appProperties has {{ key='album' and value='{quote(key)}' }}",
    )
    if found:
        await check_parent(request, found["id"])
        return await folder_id(request, slot, found["id"])
    parent = root_id
    for index, name in enumerate(path):
        leaf = index == len(path) - 1
        part = slot if leaf else f"path:{parent}/{name}"
        child = (
            None if leaf else await find_folder(request, f"'{parent}' in parents and name='{quote(name)}'")
        )
        if child:
            parent = child["id"]
            continue
        reserved = await folder_id(request, part, await new_id(request))
        data = {
            "id": reserved,
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent],
        }
        if leaf:
            data["appProperties"] = {"hubRoot": root_id, "album": key}
        try:
            await call(request, "files?supportsAllDrives=true&fields=id", "POST", data)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            await check_parent(request, reserved)
        parent = reserved
    return parent


async def new_id(request):
    ids, _ = await call(request, "files/generateIds?count=1&space=drive&type=files")
    return ids["ids"][0]


async def folder_id(request, slot, candidate):
    row = await idx.query(
        request,
        """
        INSERT INTO folders VALUES (?,?,?) ON CONFLICT(root,slot) DO UPDATE SET id=id RETURNING id
    """,
        root(request),
        slot,
        candidate,
    )
    return row["id"]


async def check_parent(request, current, *, fields=""):
    # Only return the first folder's metadata after verifying its ancestry.
    folder = {}
    for depth in range(8):
        if current == root(request):
            return folder
        extra = "," + fields if fields and depth == 0 else ""
        meta, _ = await call(request, f"files/{current}?supportsAllDrives=true&fields=parents,trashed{extra}")
        if depth == 0:
            folder = meta
        if meta.get("trashed") or not meta.get("parents"):
            break
        current = meta["parents"][0]
    raise HTTPException(409, "This album is no longer in the photo archive.")


def read_ticket(request, ticket, kind):
    config, user = require(request)
    data = auth.unseal(ticket, config, kind)
    if not data or data.get("sub") != user["sub"] or data.get("root") != root(request):
        raise HTTPException(403, "Upload session expired or belongs to another user. Start a new batch.")
    return config, data


async def check_membership(request, subject):
    if request.state.internal:
        return
    try:
        allowed = await auth.volunteer_member(request, subject)
    except HTTPException as exc:
        raise HTTPException(503, "We couldn't check your volunteer access. Please try again.") from exc
    if not allowed:
        raise HTTPException(403, "You no longer have access to upload photos. Please contact a group admin.")


def upload_access(config, album, subject, folder):
    return auth.seal(
        {"batch": hashlib.sha256(album.encode()).hexdigest(), "folder": folder, "sub": subject},
        config,
        "upload_access",
        1800,
    )


def check_upload_access(request, config, data, album=None):
    if request.state.internal:
        return
    access = auth.unseal(request.headers.get("x-upload-access", ""), config, "upload_access")
    if (
        not access
        or access["sub"] != data["sub"]
        or ("folder" in data and access["folder"] != data["folder"])
        or (album and access["batch"] != hashlib.sha256(album.encode()).hexdigest())
    ):
        raise HTTPException(403, "Upload access expired. Resume the upload to check access again.")


async def reserve_numbers(request, folder, count):
    meta = await check_parent(request, folder, fields="appProperties")
    raw = meta.get("appProperties", {}).get("nextPhotoNumber", "1")
    try:
        first = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(409, "Album photo numbering needs attention.")
    if not 1 <= first <= 2**53 - 1 - count:
        raise HTTPException(409, "Album photo numbering needs attention.")
    return await idx.reserve_numbers(request, root(request), folder, first, count)


async def photo_slot(request, digest, size, owner, original=None):
    root_id = root(request)
    row = await idx.query(
        request,
        """
        SELECT * FROM (
            SELECT id,owner,digest,stored_size FROM photos WHERE root=? AND digest IN (?,?)
            UNION ALL
            SELECT id,owner,digest,stored_size FROM photos WHERE root=? AND original_digest=?
        ) ORDER BY owner IS NULL DESC, digest=? DESC LIMIT 1
    """,
        root_id,
        digest,
        original or digest,
        root_id,
        original or digest,
        digest,
    )
    if row:
        try:
            file, _ = await call(
                request,
                f"files/{row['id']}?supportsAllDrives=true&fields={PHOTO_FIELDS},imageMediaMetadata/time",
            )
        except HTTPException as exc:
            if not row["owner"] or exc.status_code != 409:
                raise
        else:
            expected_size = size if row["digest"] == digest else row["stored_size"]
            if (
                file.get("id") != row["id"]
                or file.get("trashed")
                or not file.get("size")
                or (expected_size is not None and file["size"] != str(expected_size))
                or file.get("sha256Checksum") != row["digest"]
                or not file.get("parents")
            ):
                raise HTTPException(
                    409, "The indexed photo changed in Drive. Check the archive before retrying."
                )
            await check_parent(request, file["parents"][0])
            if row["owner"]:
                await idx.verified(
                    request,
                    root_id,
                    row["digest"],
                    file["id"],
                    file.get("appProperties", {}).get("uploadToken"),
                )
            return file, None
    reserved = await idx.claim(
        request, root_id, digest, row["id"] if row else await new_id(request), owner, original, size
    )
    if not reserved:
        raise HTTPException(409, "Another upload has this photo. Retry shortly to check its album.")
    return None, reserved["id"]


def upload_name(album, original, index, caption):
    label = "-".join(re.findall(r"[a-z0-9]+", caption.lower()))
    return (
        f"{album['prefix']}_{album['first'] + index:03d}"
        + (f"_{label}" if label else "")
        + os.path.splitext(original)[1].lower()
    )


async def start_file(request, body):
    photo = body.photo
    root_id = root(request)
    config, album_data = read_ticket(request, body.album, "album")
    check_upload_access(request, config, album_data, body.album)
    if "count" not in album_data:
        raise HTTPException(403, "This upload is out of date. Start a new batch.")
    if body.index >= album_data["count"]:
        raise HTTPException(422, "Photo is outside this batch.")
    await idx.require_index(request, root_id)
    target = await check_parent(request, album_data["folder"], fields="name")
    owner = hashlib.sha256(f"{body.album}:{body.index}".encode()).hexdigest()
    existing, file_id = await photo_slot(request, body.sha256, photo.size, owner, body.original_sha256)
    if existing and existing["parents"] != [album_data["folder"]]:
        source = existing["parents"][0]
        current, _ = await call(request, f"files/{source}?supportsAllDrives=true&fields=name,appProperties")
        ticket = auth.seal(
            {
                "sub": album_data["sub"],
                "root": root_id,
                "id": existing["id"],
                "nonce": os.urandom(16).hex(),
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
    if existing:
        return {"verified": True, "duplicate": True, "folder_url": FOLDER_URL + album_data["folder"]}
    caption = body.caption
    automatic = caption is None and all(captions.settings(request))
    if automatic and body.preview:
        caption = await captions.describe(request, root_id, body.preview)
    pending = automatic and not caption
    name = upload_name(album_data, photo.name, body.index, caption or "")
    mime = MIMES[os.path.splitext(photo.name)[1].lower()]
    token = await idx.begin_upload(
        request, root_id, file_id, album_data["folder"], RECOVERY_SECONDS, name if pending else ""
    )
    _, location = await call(
        request,
        "files?uploadType=resumable&supportsAllDrives=true&fields=id",
        "POST",
        {
            "id": file_id,
            "name": name,
            "parents": [album_data["folder"]],
            "appProperties": {"uploadToken": token},
        },
        {
            "X-Upload-Content-Type": mime,
            "X-Upload-Content-Length": str(photo.size),
            "Origin": config["APP_ORIGIN"],
        },
        upload=True,
    )
    parsed = urlsplit(location or "")
    if (
        parsed.scheme != "https"
        or parsed.netloc != "www.googleapis.com"
        or parsed.path != "/upload/drive/v3/files"
    ):
        raise HTTPException(502, "Drive returned an unexpected upload address.")
    receipt = auth.seal(
        {
            "sub": album_data["sub"],
            "root": root_id,
            "folder": album_data["folder"],
            "id": file_id,
            "size": photo.size,
            "sha256": body.sha256,
            "token": token,
        },
        config,
        "upload",
        RECOVERY_SECONDS,
    )
    session = {"url": location, "receipt": receipt, "mime": mime, "name": name, "sha256": body.sha256}
    envelope = await recovery_cipher(
        request,
        {
            "sub": album_data["sub"],
            "root": root_id,
            "exp": int(time.time()) + RECOVERY_SECONDS,
            "session": session,
        },
    )
    return {**session, "recovery": envelope, "pending_caption": pending}


def matches_receipt(file, data):
    return (
        file.get("id") == data["id"]
        and not file.get("trashed")
        and file.get("size") == str(data["size"])
        and file.get("sha256Checksum") == data["sha256"]
    )


async def complete(request, receipt):
    _, data = read_ticket(request, receipt, "upload")
    await check_parent(request, data["folder"])
    file, _ = await call(request, f"files/{data['id']}?supportsAllDrives=true&fields={PHOTO_FIELDS}")
    token = file.get("appProperties", {}).get("uploadToken")
    if (
        not matches_receipt(file, data)
        or file.get("parents") != [data["folder"]]
        or (data.get("token") and not token)
    ):
        raise HTTPException(
            409, "Drive has not confirmed the expected file contents and destination. Retry verification."
        )
    await idx.verified(request, root(request), data["sha256"], data["id"], token)
    return {"verified": True, "folder_url": FOLDER_URL + data["folder"]}


async def move_photo(request, ticket):
    root_id = root(request)
    _, data = read_ticket(request, ticket, "move")
    await check_membership(request, data["sub"])
    async with idx.moving(request, root_id, data["id"]):
        await check_parent(request, data["folder"])
        await check_parent(request, data["from"])
        file, _ = await call(request, f"files/{data['id']}?supportsAllDrives=true&fields={PHOTO_FIELDS}")
        if not matches_receipt(file, data):
            raise HTTPException(
                409, "The photo changed after you reviewed it. Check the album and try again."
            )
        token = hashlib.sha256(ticket.encode()).hexdigest()
        if file.get("parents") == [data["from"]]:
            params = urlencode(
                {
                    "addParents": data["folder"],
                    "removeParents": data["from"],
                    "supportsAllDrives": "true",
                    "fields": PHOTO_FIELDS,
                }
            )
            file, _ = await call(
                request, f"files/{data['id']}?" + params, "PATCH", {"appProperties": {"moveToken": token}}
            )
            if not matches_receipt(file, data) or file.get("appProperties", {}).get("moveToken") != token:
                raise HTTPException(409, "Drive could not confirm this move. Check the album.")
        if file.get("parents") != [data["folder"]]:
            raise HTTPException(409, "The photo has moved. Check its location before trying again.")
        if file.get("appProperties", {}).get("moveToken") == token:
            await idx.query(
                request,
                """
                INSERT INTO photo_activity(token,root,file_id,email,from_album,album)
                VALUES (?,?,?,?,?,?) ON CONFLICT(token) DO NOTHING RETURNING token
            """,
                token,
                root_id,
                data["id"],
                request.state.user["email"],
                data["from"],
                data["folder"],
            )
        return {"verified": True, "folder_url": FOLDER_URL + data["folder"]}
