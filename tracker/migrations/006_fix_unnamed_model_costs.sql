-- Migration 6: early requests were logged before the app handled replies that don't name their model,
-- so they were saved as model 'None' with no cost. They were all sent to Claude Opus 5.5
-- ($4 in / $20 out per million tokens), so price them at that.

UPDATE ai_usage
SET model = 'claude-opus-5-5',
    cost_usd = (input_tokens * 4.0 + output_tokens * 20.0) / 1000000
WHERE model IN ('None', '') AND cost_usd IS NULL;
