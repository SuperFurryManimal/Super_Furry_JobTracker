-- Migration 5: several source documents for Claude (old resumes, LinkedIn export, project lists…).
-- Only the extracted text is kept; Claude reads all of them alongside the pasted master resume.

CREATE TABLE ai_documents (
    id          INTEGER PRIMARY KEY,
    filename    TEXT NOT NULL,
    text        TEXT NOT NULL,      -- extracted text; editable in case extraction got something wrong
    added_at    TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
