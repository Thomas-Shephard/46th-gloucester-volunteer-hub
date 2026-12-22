ALTER TABLE caption_jobs ADD COLUMN activity_only INTEGER NOT NULL DEFAULT 0
    CHECK (activity_only IN (0, 1));
