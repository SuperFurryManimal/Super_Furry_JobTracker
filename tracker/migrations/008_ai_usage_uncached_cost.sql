-- Migration 8: what each request would have cost with no caching, so the Claude page can show whether
-- caching is saving money. Requests logged before caching existed cost the same either way.

ALTER TABLE ai_usage ADD COLUMN cost_uncached_usd REAL;
UPDATE ai_usage SET cost_uncached_usd = cost_usd WHERE cache_read_tokens = 0 AND cache_write_tokens = 0;
