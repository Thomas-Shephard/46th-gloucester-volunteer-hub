import json
import re
from datetime import date
from typing import NamedTuple
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException

from .. import google, http
from ..config import binding
from . import upload_index

API = "https://www.googleapis.com/drive/v3/"
FOLDER_URL = "https://drive.google.com/drive/folders/"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
MAX_ALBUM_PAGES = 5
ALBUM_DATE_PREFIX = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2} ")
DUPLICATE_FOLDERS = "Duplicate album folders found. Ask a group admin to check them."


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


async def list_folders(request, query, fields, *, page_size=1000):
    params = {
        "q": "trashed = false and mimeType = 'application/vnd.google-apps.folder' and " + query,
        "fields": f"files({fields}),nextPageToken,incompleteSearch",
        "pageSize": page_size,
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    }
    tokens = set()
    for _ in range(MAX_ALBUM_PAGES):
        page = await request_json(request, "files?" + urlencode(params))
        if page.get("incompleteSearch"):
            break
        for folder in page["files"]:
            yield folder
        token = page.get("nextPageToken")
        if not token:
            return
        if token in tokens:
            break
        tokens.add(token)
        params["pageToken"] = token
    raise HTTPException(503, "Drive couldn't finish searching for albums. Please try again later.")


async def find_folder(request, query: str) -> str | None:
    found = None
    async for folder in list_folders(request, query, "id", page_size=2):
        if found is not None and found != folder["id"]:
            raise HTTPException(409, DUPLICATE_FOLDERS)
        found = folder["id"]
    return found


class EventFolder(NamedTuple):
    id: str
    section: str
    day: date | None
    title: str


async def event_folders(request, root_id, year: int):
    root = escape_query_value(root_id)
    year_folder = await find_folder(request, f"'{root}' in parents and name='{year}'")
    if not year_folder:
        return {}

    sections = {
        folder["id"]: folder["name"]
        async for folder in list_folders(request, f"'{year_folder}' in parents", "id,name")
    }
    if not sections:
        return {}

    parents = " or ".join(f"'{folder_id}' in parents" for folder_id in sections)
    query = f"({parents}) and appProperties has {{ key='hubRoot' and value='{root}' }}"
    albums = {}
    async for folder in list_folders(request, query, "id,name,parents,appProperties"):
        key = folder.get("appProperties", {}).get("album", "")
        if not key.startswith(("manual:", "live:")):
            continue
        parent_ids = folder.get("parents")
        if not parent_ids or parent_ids[0] not in sections:
            continue
        name = folder["name"]
        stamp, _, title = name.partition(" ")
        try:
            day = date.fromisoformat(stamp) if ALBUM_DATE_PREFIX.match(name) and title else None
        except ValueError:
            day = None
        if day and day.year != year:
            continue
        if key in albums and albums[key].id != folder["id"]:
            raise HTTPException(409, DUPLICATE_FOLDERS)
        albums[key] = EventFolder(folder["id"], sections[parent_ids[0]], day, title if day else name)
    return albums


def escape_query_value(value):
    return value.replace("\\", "\\\\").replace("'", "\\'")


async def cached_folder_is_valid(request, folder_id: str) -> bool:
    try:
        await verify_folder(request, folder_id)
    except HTTPException as exc:
        if exc.status_code == 409:
            return False
        raise
    return True


async def get_or_create_album(request, path, key):
    root_id = binding(request, "GOOGLE_DRIVE_PHOTO_ARCHIVE_ID")
    slot = "album:" + key
    cached = await upload_index.find_folder(request, root_id, slot)
    if cached and await cached_folder_is_valid(request, cached):
        return cached

    folder = await find_folder(
        request,
        f"appProperties has {{ key='hubRoot' and value='{root_id}' }} "
        f"and appProperties has {{ key='album' and value='{escape_query_value(key)}' }}",
    )
    if folder:
        await verify_folder(request, folder)
        reserved = await upload_index.reserve_folder(request, root_id, slot, folder, previous=cached)
        if reserved != folder:
            raise HTTPException(409, "The album changed. Please try again.")
        return folder

    parent = root_id
    for name in path[:-1]:
        child = await find_folder(request, f"'{parent}' in parents and name='{escape_query_value(name)}'")
        if child:
            parent = child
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


class OutsideArchive(HTTPException):
    pass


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
        if meta.get("trashed") or meta.get("parents") == []:
            raise OutsideArchive(409, "This album is no longer in the photo archive.")
        if not meta.get("parents"):
            break
        current = meta["parents"][0]
    raise HTTPException(409, "Could not verify the album's location in the photo archive.")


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


async def start_resumable_upload(request, metadata, size, origin):
    response = await _send(
        request,
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&supportsAllDrives=true&fields=id",
        "POST",
        metadata,
        {"X-Upload-Content-Type": "image/jpeg", "X-Upload-Content-Length": str(size), "Origin": origin},
    )
    validate_upload_url(response.location)
    return response.location
