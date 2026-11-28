-- Migration 11: "Analyse & draft" runs in the background, so you can leave the page while Claude works.
-- One row per run you started. A finished run's row stays until you open that application (so the
-- header can say "ready"); a failed run's row keeps the error until you dismiss it or try again.

CREATE TABLE ai_jobs (
    id             INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    instructions   TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL,              -- running | done | failed
    error          TEXT,                       -- why it failed, safe to show
    draft_id       INTEGER,                    -- the draft it produced, once done
    started_at     TEXT NOT NULL,
    finished_at    TEXT
);
CREATE INDEX idx_ai_jobs_app ON ai_jobs(application_id);
