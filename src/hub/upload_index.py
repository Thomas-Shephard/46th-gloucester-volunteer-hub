import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request

RESERVATION_SECONDS = 300
MOVE_LOCK_SECONDS = 600


async def query(request: Request, sql: str, *args):
    from pyodide.ffi import JsException

    try:
        return await request.scope["env"].UPLOADS.prepare(sql).bind(*args).first()
    except JsException:
        raise HTTPException(503, "Upload index unavailable. Please retry shortly.") from None


async def require_index(request: Request, root_id: str) -> None:
    if not await query(request, "SELECT 1 FROM indexed_roots WHERE root_id = ?", root_id):
        raise HTTPException(503, "The Drive index has not been initialised for this folder.")


async def prepare_batch(request: Request, root_id: str) -> None:
    await require_index(request, root_id)
    await query(request, "DELETE FROM batch_positions WHERE expires_at <= unixepoch()")
    # A completed Drive transfer can still need attribution after its recovery URL expires.
    await query(
        request,
        "UPDATE upload_attempts SET upload_url = NULL, expires_at = NULL WHERE expires_at <= unixepoch()",
    )


async def find_folder(request: Request, root_id: str, slot: str) -> str | None:
    row = await query(request, "SELECT folder_id FROM folders WHERE root_id = ? AND slot = ?", root_id, slot)
    return row["folder_id"] if row else None


async def reserve_folder(
    request: Request, root_id: str, slot: str, candidate: str, *, previous: str | None = None
) -> str:
    row = await query(
        request,
        """
        INSERT INTO folders (root_id, slot, folder_id) VALUES (?, ?, ?)
        ON CONFLICT (root_id, slot) DO UPDATE SET
            folder_id = CASE WHEN folder_id = ? THEN excluded.folder_id ELSE folder_id END
        RETURNING folder_id
        """,
        root_id,
        slot,
        candidate,
        previous or "",
    )
    return row["folder_id"]


async def reserve_numbers(request: Request, root_id: str, folder_id: str, count: int) -> int:
    row = await query(
        request,
        """
        INSERT INTO counters (root_id, folder_id, next_number)
        VALUES (?, ?, ?)
        ON CONFLICT (root_id, folder_id) DO UPDATE SET next_number = next_number + ?
        RETURNING next_number
        """,
        root_id,
        folder_id,
        1 + count,
        count,
    )
    return row["next_number"] - count


async def claim_position(
    request: Request, root_id: str, owner: str, original_sha256: str, expires_at: int
) -> None:
    row = await query(
        request,
        """
        INSERT INTO batch_positions (owner, original_sha256, expires_at)
        SELECT ?, ?, ? FROM indexed_roots WHERE root_id = ?
        ON CONFLICT (owner) DO UPDATE SET expires_at = excluded.expires_at
        WHERE original_sha256 = excluded.original_sha256
        RETURNING owner
        """,
        owner,
        original_sha256,
        expires_at,
        root_id,
    )
    if not row:
        await require_index(request, root_id)
        raise HTTPException(409, "This place in the batch belongs to another photo. Start a new batch.")


async def find_photo(request: Request, root_id: str, sha256: str, original_sha256: str | None) -> dict | None:
    return await query(
        request,
        """
        SELECT * FROM (
            SELECT file_id, reservation_owner, sha256, stored_size
            FROM photos WHERE root_id = ?1 AND sha256 IN (?2, ?3)
            UNION ALL
            SELECT file_id, reservation_owner, sha256, stored_size
            FROM photos WHERE root_id = ?1 AND original_sha256 IN (?2, ?3)
        )
        ORDER BY reservation_owner IS NULL DESC, sha256 = ?2 DESC
        LIMIT 1
        """,
        root_id,
        sha256,
        original_sha256 or sha256,
    )


async def reserve_photo(
    request: Request,
    root_id: str,
    sha256: str,
    file_id: str,
    owner: str,
    original_sha256: str | None = None,
    size: int = 0,
) -> str | None:
    # A concurrent upload may have saved the original as its stored file, or vice versa.
    row = await query(
        request,
        """
        WITH incoming(root_id, sha256, file_id, owner, original_sha256, size) AS (
            VALUES (?, ?, ?, ?, nullif(?, ''), nullif(?, 0))
        )
        INSERT INTO photos (
            root_id, sha256, file_id, reservation_owner, expires_at, original_sha256, stored_size
        )
        SELECT root_id, sha256, file_id, owner, unixepoch() + ?, original_sha256, size
        FROM incoming AS i
        WHERE NOT EXISTS (
            SELECT 1 FROM photos
            WHERE root_id = i.root_id AND original_sha256 = i.sha256 AND file_id <> i.file_id
        ) AND NOT EXISTS (
            SELECT 1 FROM photos
            WHERE root_id = i.root_id AND sha256 = i.original_sha256 AND file_id <> i.file_id
        )
        ON CONFLICT DO UPDATE SET
            reservation_owner = excluded.reservation_owner,
            expires_at = excluded.expires_at,
            sha256 = excluded.sha256,
            stored_size = excluded.stored_size,
            original_sha256 = excluded.original_sha256
        WHERE reservation_owner IS NOT NULL
          AND (expires_at <= unixepoch() OR reservation_owner = excluded.reservation_owner)
        RETURNING file_id
        """,
        root_id,
        sha256,
        file_id,
        owner,
        original_sha256 or "",
        size,
        RESERVATION_SECONDS,
    )
    return row["file_id"] if row else None


async def record_attempt(
    request: Request,
    token: str,
    root_id: str,
    file_id: str,
    album_id: str,
    upload_url: str,
    lifetime: int,
    pending_name: str,
    owner: str,
) -> None:
    row = await query(
        request,
        """
        INSERT INTO upload_attempts (
            token, root_id, file_id, email, album_id, upload_url, expires_at, pending_name,
            sha256, original_sha256, stored_size
        )
        SELECT ?1, ?2, ?3, ?4, ?5, ?6, unixepoch() + ?7, nullif(?8, ''),
               sha256, original_sha256, stored_size
        FROM photos
        WHERE root_id = ?2 AND file_id = ?3 AND reservation_owner = ?9
        RETURNING token
        """,
        token,
        root_id,
        file_id,
        request.state.session.user.email,
        album_id,
        upload_url,
        lifetime,
        pending_name,
        owner,
    )
    if not row:
        raise HTTPException(409, "This photo is no longer reserved. Please retry the upload.")


async def pending_upload_url(request: Request, token: str, root_id: str, file_id: str, album_id: str) -> str:
    row = await query(
        request,
        """
        SELECT upload_url FROM upload_attempts
        WHERE token = ? AND root_id = ? AND file_id = ? AND album_id = ?
          AND expires_at > unixepoch()
        """,
        token,
        root_id,
        file_id,
        album_id,
    )
    if not row:
        raise HTTPException(409, "This upload is no longer pending. Check Drive before starting again.")
    return row["upload_url"]


async def confirm_upload(
    request: Request, root_id: str, sha256: str, file_id: str, token: str | None, size: int, album_id: str
) -> None:
    if not token:
        raise HTTPException(409, "Drive has not confirmed the upload reference. Please try again.")
    # A late transfer can finish after a different encoding has reclaimed the reservation.
    row = await query(
        request,
        """
        UPDATE photos
        SET sha256 = attempt.sha256,
            original_sha256 = attempt.original_sha256,
            stored_size = attempt.stored_size,
            reservation_owner = NULL,
            expires_at = 0,
            upload_token = attempt.token
        FROM upload_attempts AS attempt
        WHERE attempt.token = ? AND attempt.root_id = ? AND attempt.file_id = ?
          AND attempt.sha256 = ? AND attempt.stored_size = ? AND attempt.album_id = ?
          AND photos.root_id = attempt.root_id AND photos.file_id = attempt.file_id
          AND photos.reservation_owner IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM photos AS other
              WHERE other.root_id = photos.root_id AND other.file_id <> photos.file_id
                AND other.sha256 IN (attempt.sha256, attempt.original_sha256)
          )
          AND NOT EXISTS (
              SELECT 1 FROM photos AS other
              WHERE other.root_id = photos.root_id AND other.file_id <> photos.file_id
                AND other.original_sha256 IN (attempt.sha256, attempt.original_sha256)
          )
        RETURNING file_id
        """,
        token,
        root_id,
        file_id,
        sha256,
        size,
        album_id,
    )
    if row:
        return

    already_confirmed = await query(
        request,
        """
        SELECT 1 FROM photos
        WHERE root_id = ? AND file_id = ? AND sha256 = ? AND upload_token = ? AND stored_size = ?
        """,
        root_id,
        file_id,
        sha256,
        token,
        size,
    )
    if not already_confirmed:
        raise HTTPException(409, "Could not verify this upload. Please check the album before retrying.")


@asynccontextmanager
async def lock_photo(request: Request, root_id: str, file_id: str) -> AsyncGenerator[None]:
    owner = secrets.token_hex(16)
    row = await query(
        request,
        """
        INSERT INTO move_locks (root_id, file_id, owner, expires_at)
        VALUES (?, ?, ?, unixepoch() + ?)
        ON CONFLICT (root_id, file_id) DO UPDATE SET
            owner = excluded.owner, expires_at = excluded.expires_at
        WHERE expires_at <= unixepoch()
        RETURNING file_id
        """,
        root_id,
        file_id,
        owner,
        MOVE_LOCK_SECONDS,
    )
    if not row:
        raise HTTPException(409, "Someone is updating this photo. Try again shortly.")
    try:
        yield
    finally:
        await query(
            request,
            "DELETE FROM move_locks WHERE root_id = ? AND file_id = ? AND owner = ?",
            root_id,
            file_id,
            owner,
        )


async def record_move(
    request: Request, root_id: str, file_id: str, previous_album_id: str, album_id: str, token: str
) -> None:
    await query(
        request,
        """
        INSERT INTO photo_activity (token, root_id, file_id, email, previous_album_id, album_id)
        VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (token) DO NOTHING
        """,
        token,
        root_id,
        file_id,
        request.state.session.user.email,
        previous_album_id,
        album_id,
    )
