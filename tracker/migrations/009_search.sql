-- Migration 9: job search. Listings fetched from job sites, deduplicated, and kept so you can
-- dismiss or track them. Searching filters these stored listings; "Refresh" fetches new ones.

-- One row per source the app knows about (see tracker/search/sources.py for the list).
CREATE TABLE search_sources (
    key           TEXT PRIMARY KEY,         -- e.g. 'reed', 'adzuna', 'dwp_digital'
    enabled       INTEGER NOT NULL DEFAULT 1,
    last_run      TEXT,                     -- last attempt
    last_ok       TEXT,                     -- last successful fetch
    last_count    INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT NOT NULL DEFAULT '',
    blocked_until TEXT                      -- after a 403/429, leave the site alone until then
);

-- One row per job, merged across the sites it was seen on.
CREATE TABLE search_results (
    id             INTEGER PRIMARY KEY,
    fingerprint    TEXT NOT NULL UNIQUE,    -- normalised company + title + town, for dedupe
    title          TEXT NOT NULL,
    company        TEXT NOT NULL DEFAULT '',
    location       TEXT NOT NULL DEFAULT '',
    area           TEXT NOT NULL DEFAULT 'uk', -- 'near', 'remote', 'uk', 'unknown'
    salary         TEXT NOT NULL DEFAULT '',  -- as advertised, e.g. '£45,000 – £55,000 per year'
    day_rate       TEXT NOT NULL DEFAULT '',  -- contract rate as advertised, e.g. '£450 per day'
    work_type      TEXT NOT NULL DEFAULT '',  -- 'permanent', 'contract', or '' when the advert doesn't say
    ir35           TEXT NOT NULL DEFAULT '',  -- 'inside', 'outside', or ''
    description    TEXT NOT NULL DEFAULT '',  -- plain-text summary/extract from the source
    url            TEXT NOT NULL,             -- link to the advert (from the first source that found it)
    links          TEXT NOT NULL DEFAULT '{}',-- JSON {source key: advert URL} for every source that listed it
    posted_on      TEXT,                      -- 'YYYY-MM-DD' when the source gives one
    first_seen     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    state          TEXT NOT NULL DEFAULT 'active', -- 'active', 'dismissed' or 'tracked'
    application_id INTEGER REFERENCES applications(id) ON DELETE SET NULL
);
CREATE INDEX idx_search_results_state ON search_results(state, area);
CREATE INDEX idx_search_results_url ON search_results(url);

-- A log of each source fetch, so a broken or blocked source is easy to spot.
CREATE TABLE search_runs (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    seconds     REAL NOT NULL DEFAULT 0,
    found       INTEGER NOT NULL DEFAULT 0,
    added       INTEGER NOT NULL DEFAULT 0,
    error       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_search_runs_source ON search_runs(source, started_at);
