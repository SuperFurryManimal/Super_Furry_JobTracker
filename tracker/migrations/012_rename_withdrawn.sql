-- Rename the "Withdrawn" status to "Not for me".
UPDATE applications SET status = 'Not for me' WHERE status = 'Withdrawn';
UPDATE status_history SET status = 'Not for me' WHERE status = 'Withdrawn';
