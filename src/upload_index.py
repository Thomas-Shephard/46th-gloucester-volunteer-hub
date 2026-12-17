"""One atomic SQLite statement per reservation. D1 is shared by all Workers."""

import secrets
from contextlib import asynccontextmanager

from fastapi import HTTPException


async def query(request, sql, *args):
    env = request.scope.get("env")
    if env is None:
        db = getattr(request.app.state, "upload_db", None)
        if db is None:
            raise HTTPException(503, "Start the uploader with Wrangler and D1.")
        row = db.execute(sql, args).fetchone()
        return dict(row) if row else None
    try:
        return await env.UPLOADS.prepare(sql).bind(*args).first()
    except Exception as exc:
        print("Upload index error:", type(exc).__name__)
        raise HTTPException(503, "Upload index unavailable. Please retry shortly.") from exc


async def require_index(request, root):
    if not await query(request, "SELECT root FROM indexed_roots WHERE root=?", root):
        raise HTTPException(503, "The Drive index has not been initialised for this folder.")


async def reserve_numbers(request, root, folder, first, count):
    await query(request, "DELETE FROM upload_attempts WHERE expires < unixepoch() RETURNING token")
    row = await query(
        request,
        """
        INSERT INTO counters VALUES (?, ?, ? + ?)
        ON CONFLICT(root, folder) DO UPDATE SET next_number = next_number + ?
        RETURNING next_number
    """,
        root,
        folder,
        first,
        count,
        count,
    )
    return row["next_number"] - count


async def claim(request, root, digest, file_id, owner, original=None, size=0):
    # Keep the Drive ID across retries, even if a previous transfer finished late.
    return await query(
        request,
        """
        INSERT INTO photos(root,digest,id,owner,expires,original_digest,stored_size)
        VALUES (?, ?, ?, ?, unixepoch()+300, nullif(?,''), nullif(?,0))
        ON CONFLICT DO UPDATE SET owner=excluded.owner, expires=excluded.expires,
            digest=excluded.digest, stored_size=excluded.stored_size, original_digest=excluded.original_digest
        WHERE owner IS NOT NULL AND (expires <= unixepoch() OR owner=excluded.owner)
        RETURNING id
    """,
        root,
        digest,
        file_id,
        owner,
        original or "",
        size,
    )


async def begin_upload(request, root, file_id, album, lifetime, pending_name):
    token = secrets.token_hex(16)
    await query(
        request,
        """
        INSERT INTO upload_attempts VALUES (?,?,?,?,?,unixepoch()+?,nullif(?,'')) RETURNING token
    """,
        token,
        root,
        file_id,
        request.state.user["email"],
        album,
        lifetime,
        pending_name,
    )
    return token


async def verified(request, root, digest, file_id, token=""):
    # A late transfer can win after a different browser reclaimed the same Drive ID.
    # Use the bytes Drive verified before the activity trigger queues a caption.
    row = await query(
        request,
        """
        UPDATE OR IGNORE photos SET digest=?, owner=NULL, expires=0,
            stored_size=CASE WHEN digest=? THEN stored_size END
        WHERE root=? AND id=? AND (digest=? OR owner IS NOT NULL)
        RETURNING id
    """,
        digest,
        digest,
        root,
        file_id,
        digest,
    )
    if not row:
        raise HTTPException(409, "The upload reservation changed. Check the album before retrying.")
    if token:
        row = await query(
            request,
            """
            INSERT INTO photo_activity(token,root,file_id,email,album)
            SELECT token,root,file_id,email,album FROM upload_attempts
            WHERE token=? AND root=? AND file_id=?
            RETURNING token
        """,
            token,
            root,
            file_id,
        )
        if not row and not await query(
            request,
            """
            SELECT token FROM photo_activity WHERE token=? AND root=? AND file_id=? AND from_album IS NULL
        """,
            token,
            root,
            file_id,
        ):
            raise HTTPException(
                409, "Upload attribution unavailable. Ask an administrator to check the file."
            )


@asynccontextmanager
async def moving(request, root, file_id):
    owner = secrets.token_hex(16)
    row = await query(
        request,
        """
        INSERT INTO move_locks VALUES (?,?,?,unixepoch()+600)
        ON CONFLICT(root,id) DO UPDATE SET owner=excluded.owner, expires=excluded.expires
        WHERE expires <= unixepoch() RETURNING id
    """,
        root,
        file_id,
        owner,
    )
    if not row:
        raise HTTPException(409, "Someone is moving this photo. Try again shortly.")
    try:
        yield
    finally:
        await query(
            request,
            "DELETE FROM move_locks WHERE root=? AND id=? AND owner=? RETURNING id",
            root,
            file_id,
            owner,
        )
