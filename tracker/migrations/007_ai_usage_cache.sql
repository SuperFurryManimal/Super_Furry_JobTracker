-- Migration 7: record how much of each request was read from, or written to, Anthropic's prompt cache.
-- input_tokens already includes both, as "everything Claude read".

ALTER TABLE ai_usage ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ai_usage ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0;
