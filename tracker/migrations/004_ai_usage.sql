-- Migration 4: what each Claude request used and roughly cost, so spend is visible in the app.
-- Rows outlive the drafts and applications they belong to, so the totals stay accurate.

CREATE TABLE ai_usage (
    id               INTEGER PRIMARY KEY,
    purpose          TEXT NOT NULL,             -- 'draft', 'draft failed' or 'resume transcription'
    application_id   INTEGER REFERENCES applications(id) ON DELETE SET NULL,
    draft_id         INTEGER REFERENCES ai_drafts(id) ON DELETE SET NULL,
    model            TEXT NOT NULL,             -- the model(s) that actually ran, e.g. after a fallback
    input_tokens     INTEGER NOT NULL DEFAULT 0,
    output_tokens    INTEGER NOT NULL DEFAULT 0, -- includes thinking_tokens
    thinking_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd         REAL,                      -- estimate from list prices; NULL if the model's price is unknown
    created_at       TEXT NOT NULL
);
CREATE INDEX idx_ai_usage_draft ON ai_usage(draft_id);
