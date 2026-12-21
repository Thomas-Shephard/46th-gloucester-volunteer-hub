CREATE TABLE indexed_roots (
    root_id TEXT PRIMARY KEY,
    captions_paused_until INTEGER
) STRICT;

CREATE TABLE folders (
    root_id TEXT NOT NULL REFERENCES indexed_roots(root_id),
    slot TEXT NOT NULL,
    folder_id TEXT NOT NULL,
    PRIMARY KEY (root_id, slot)
) STRICT;

CREATE TABLE counters (
    root_id TEXT NOT NULL REFERENCES indexed_roots(root_id),
    folder_id TEXT NOT NULL,
    next_number INTEGER NOT NULL CHECK (next_number > 0),
    PRIMARY KEY (root_id, folder_id)
) STRICT;

CREATE TABLE batch_positions (
    owner TEXT PRIMARY KEY,
    original_sha256 TEXT NOT NULL,
    expires_at INTEGER NOT NULL
) STRICT;

CREATE INDEX positions_expiry ON batch_positions (expires_at);

-- Volunteers can share a link before the Drive index is ready.
CREATE TABLE album_links (
    id TEXT PRIMARY KEY DEFAULT (lower(hex(randomblob(16)))),
    root_id TEXT NOT NULL,
    album_json TEXT NOT NULL CHECK (json_valid(album_json)),
    UNIQUE (root_id, album_json)
) STRICT;

-- The indexer writes photos before marking the root ready for uploads.
CREATE TABLE photos (
    root_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    original_sha256 TEXT,
    stored_size INTEGER CHECK (stored_size > 0),
    reservation_owner TEXT,
    expires_at INTEGER NOT NULL DEFAULT 0,
    upload_token TEXT,
    PRIMARY KEY (root_id, file_id),
    UNIQUE (root_id, sha256)
) STRICT;

CREATE UNIQUE INDEX photo_originals ON photos (root_id, original_sha256)
WHERE original_sha256 IS NOT NULL;

CREATE TABLE move_locks (
    root_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (root_id, file_id),
    FOREIGN KEY (root_id, file_id) REFERENCES photos (root_id, file_id)
) STRICT;

CREATE TABLE upload_attempts (
    token TEXT PRIMARY KEY,
    root_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    email TEXT NOT NULL,
    album_id TEXT NOT NULL,
    expires_at INTEGER,
    sha256 TEXT NOT NULL,
    original_sha256 TEXT,
    stored_size INTEGER NOT NULL CHECK (stored_size > 0),
    upload_url TEXT,
    pending_name TEXT,
    CHECK ((upload_url IS NULL) = (expires_at IS NULL)),
    FOREIGN KEY (root_id, file_id) REFERENCES photos (root_id, file_id)
) STRICT;

CREATE INDEX attempts_by_file ON upload_attempts (root_id, file_id);
CREATE INDEX attempts_expiry ON upload_attempts (expires_at) WHERE expires_at IS NOT NULL;

CREATE TABLE photo_activity (
    token TEXT PRIMARY KEY,
    root_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    email TEXT NOT NULL,
    previous_album_id TEXT,
    album_id TEXT NOT NULL,
    recorded_at INTEGER NOT NULL DEFAULT (unixepoch()),
    FOREIGN KEY (root_id, file_id) REFERENCES photos (root_id, file_id)
) STRICT;

CREATE UNIQUE INDEX original_upload ON photo_activity (root_id, file_id)
WHERE previous_album_id IS NULL;

CREATE INDEX file_history ON photo_activity (root_id, file_id, recorded_at);

CREATE TABLE caption_jobs (
    root_id TEXT NOT NULL,
    file_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    name TEXT NOT NULL,
    due_at INTEGER NOT NULL DEFAULT (unixepoch()),
    failures INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
    PRIMARY KEY (root_id, file_id),
    FOREIGN KEY (root_id, file_id) REFERENCES photos (root_id, file_id)
) STRICT;

CREATE INDEX caption_due ON caption_jobs (root_id, due_at);

-- Verification, attribution and caption scheduling must succeed together.
CREATE TRIGGER record_upload AFTER UPDATE OF upload_token ON photos
WHEN NEW.upload_token IS NOT NULL
BEGIN
    INSERT INTO photo_activity (token, root_id, file_id, email, album_id)
    SELECT token, root_id, file_id, email, album_id
    FROM upload_attempts
    WHERE token = NEW.upload_token AND root_id = NEW.root_id AND file_id = NEW.file_id;

    SELECT RAISE(ABORT, 'Missing upload attempt') WHERE changes() = 0;

    INSERT INTO caption_jobs (root_id, file_id, sha256, name)
    SELECT root_id, file_id, NEW.sha256, pending_name
    FROM upload_attempts
    WHERE token = NEW.upload_token AND pending_name IS NOT NULL;

    DELETE FROM upload_attempts WHERE root_id = NEW.root_id AND file_id = NEW.file_id;
END;
