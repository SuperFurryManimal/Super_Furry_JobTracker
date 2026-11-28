-- Migration 1: initial schema. Dates are ISO text: 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS' (local time).

CREATE TABLE applications (
    id              INTEGER PRIMARY KEY,
    title           TEXT NOT NULL,
    company         TEXT NOT NULL,
    location        TEXT NOT NULL DEFAULT '',
    salary          TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT '',
    advert_url      TEXT NOT NULL DEFAULT '',
    job_description TEXT NOT NULL DEFAULT '',
    jd_saved_at     TEXT,                       -- when the job description was last saved/changed
    notes           TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'Saved',
    date_added      TEXT NOT NULL,
    date_applied    TEXT,
    deadline        TEXT,
    updated_at      TEXT NOT NULL,
    deleted_at      TEXT,                       -- set when moved to Trash (soft delete)
    is_example      INTEGER NOT NULL DEFAULT 0  -- seeded demo records, removable in one click
);

CREATE TABLE status_history (
    id             INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    status         TEXT NOT NULL,
    changed_on     TEXT NOT NULL,               -- the date it happened (editable, can be backdated)
    note           TEXT NOT NULL DEFAULT '',
    recorded_at    TEXT NOT NULL
);
CREATE INDEX idx_history_app ON status_history(application_id);

CREATE TABLE attachments (
    id             INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    label          TEXT NOT NULL,
    kind           TEXT NOT NULL DEFAULT 'file', -- 'file' or 'link'
    stored_path    TEXT,                         -- relative to the data folder, e.g. attachments/0003-acme/cv.pdf
    original_name  TEXT,
    mime_type      TEXT,
    size_bytes     INTEGER,
    url            TEXT,                         -- for 'link' attachments (portfolio etc.)
    added_at       TEXT NOT NULL,
    deleted_at     TEXT                          -- soft-removed; file stays on disk
);
CREATE INDEX idx_attachments_app ON attachments(application_id);

CREATE TABLE contacts (
    id             INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT '',
    email          TEXT NOT NULL DEFAULT '',
    phone          TEXT NOT NULL DEFAULT '',
    notes          TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);
CREATE INDEX idx_contacts_app ON contacts(application_id);

-- Full-text search index, kept in sync with `applications` by the triggers below.
CREATE VIRTUAL TABLE applications_fts USING fts5(
    title, company, job_description, notes,
    content='applications', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER applications_ai AFTER INSERT ON applications BEGIN
    INSERT INTO applications_fts(rowid, title, company, job_description, notes)
    VALUES (new.id, new.title, new.company, new.job_description, new.notes);
END;

CREATE TRIGGER applications_ad AFTER DELETE ON applications BEGIN
    INSERT INTO applications_fts(applications_fts, rowid, title, company, job_description, notes)
    VALUES ('delete', old.id, old.title, old.company, old.job_description, old.notes);
END;

CREATE TRIGGER applications_au AFTER UPDATE OF title, company, job_description, notes ON applications BEGIN
    INSERT INTO applications_fts(applications_fts, rowid, title, company, job_description, notes)
    VALUES ('delete', old.id, old.title, old.company, old.job_description, old.notes);
    INSERT INTO applications_fts(rowid, title, company, job_description, notes)
    VALUES (new.id, new.title, new.company, new.job_description, new.notes);
END;
