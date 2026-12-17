CREATE TABLE folders (
    root TEXT NOT NULL, slot TEXT NOT NULL, id TEXT NOT NULL,
    PRIMARY KEY (root, slot)
);
CREATE TABLE counters (
    root TEXT NOT NULL, folder TEXT NOT NULL, next_number INTEGER NOT NULL CHECK(next_number > 0),
    PRIMARY KEY (root, folder)
);
CREATE TABLE photos (
    root TEXT NOT NULL, digest TEXT NOT NULL, id TEXT NOT NULL,
    owner TEXT, expires INTEGER NOT NULL DEFAULT 0,
    original_digest TEXT, stored_size INTEGER,
    PRIMARY KEY (root, digest)
);
CREATE TABLE move_locks (
    root TEXT NOT NULL, id TEXT NOT NULL, owner TEXT NOT NULL, expires INTEGER NOT NULL,
    PRIMARY KEY (root, id)
);
CREATE TABLE indexed_roots (root TEXT PRIMARY KEY);

CREATE UNIQUE INDEX photo_originals ON photos(root,original_digest) WHERE original_digest IS NOT NULL;
CREATE INDEX photos_by_id ON photos(root,id);

CREATE TABLE upload_attempts (
    token TEXT PRIMARY KEY, root TEXT NOT NULL, file_id TEXT NOT NULL,
    email TEXT NOT NULL, album TEXT NOT NULL, expires INTEGER NOT NULL,
    pending_name TEXT
);
CREATE INDEX attempts_expiry ON upload_attempts(expires);

CREATE TABLE photo_activity (
    token TEXT PRIMARY KEY, root TEXT NOT NULL, file_id TEXT NOT NULL,
    email TEXT NOT NULL, from_album TEXT, album TEXT NOT NULL,
    recorded_at INTEGER NOT NULL DEFAULT (unixepoch())
);
CREATE UNIQUE INDEX original_upload ON photo_activity(root,file_id) WHERE from_album IS NULL;
CREATE INDEX file_history ON photo_activity(root,file_id,recorded_at);

CREATE TABLE caption_jobs (
    root TEXT NOT NULL, file_id TEXT NOT NULL, digest TEXT NOT NULL, name TEXT NOT NULL,
    due INTEGER NOT NULL DEFAULT (unixepoch()), failures INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(root,file_id)
);
CREATE INDEX caption_due ON caption_jobs(root,due);
CREATE TABLE caption_pause (root TEXT PRIMARY KEY, until_time INTEGER NOT NULL);

CREATE TRIGGER clear_verified_attempt AFTER INSERT ON photo_activity
WHEN NEW.from_album IS NULL
BEGIN
    INSERT INTO caption_jobs(root,file_id,digest,name)
    SELECT a.root,a.file_id,p.digest,a.pending_name FROM upload_attempts a
    JOIN photos p ON p.root=a.root AND p.id=a.file_id
    WHERE a.token=NEW.token AND a.pending_name IS NOT NULL;
    DELETE FROM upload_attempts WHERE token=NEW.token;
END;

CREATE TABLE album_links (
    id TEXT PRIMARY KEY NOT NULL DEFAULT (lower(hex(randomblob(16)))),
    root TEXT NOT NULL,
    album TEXT NOT NULL,
    UNIQUE(root, album)
);
