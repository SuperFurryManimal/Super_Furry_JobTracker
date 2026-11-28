-- Migration 3: Claude-written analysis and first drafts, saved against each application.
-- Your master resume and background notes live in the `settings` table (keys ai_resume, ai_background).

CREATE TABLE ai_drafts (
    id             INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    model          TEXT NOT NULL,
    instructions   TEXT NOT NULL DEFAULT '',  -- anything extra you asked for on this run
    analysis       TEXT NOT NULL,             -- JSON: fit, strengths, gaps, suggested changes, questions
    resume         TEXT NOT NULL DEFAULT '',  -- tailored resume; starts as Claude's draft, then your edits
    cover_letter   TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE INDEX idx_ai_drafts_app ON ai_drafts(application_id);
