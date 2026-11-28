-- Migration 10: the Today, Board and Split home pages.

-- "Snooze" hides a record from the Today list until this date ('YYYY-MM-DD').
ALTER TABLE applications ADD COLUMN snoozed_until TEXT;

-- Pairs you've told the Today list are not duplicates ("Keep both"). first_id < second_id.
CREATE TABLE duplicate_dismissals (
    first_id   INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    second_id  INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    PRIMARY KEY (first_id, second_id)
);
