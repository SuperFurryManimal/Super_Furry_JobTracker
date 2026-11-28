-- Migration 2: importing applications from email, plus a small settings store.

CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Emails found by the last scan, waiting for you to review. Cleared once you decide.
CREATE TABLE email_candidates (
    id          INTEGER PRIMARY KEY,
    message_id  TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL,            -- 'confirmation', 'rejection' or 'interview'
    received_at TEXT NOT NULL,
    sender      TEXT NOT NULL DEFAULT '',
    subject     TEXT NOT NULL DEFAULT '',
    body_text   TEXT NOT NULL DEFAULT '',
    company     TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    location    TEXT NOT NULL DEFAULT '',
    advert_url  TEXT NOT NULL DEFAULT '',
    raw         BLOB,                     -- the original email, attached to the record on import
    found_at    TEXT NOT NULL
);

-- Emails you've already imported or dismissed, so they're never suggested twice.
CREATE TABLE email_seen (
    message_id TEXT PRIMARY KEY,
    decision   TEXT NOT NULL,             -- 'imported' or 'dismissed'
    decided_at TEXT NOT NULL
);
