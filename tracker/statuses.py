"""Application pipeline stages, in order."""

STATUSES = ["Saved", "Applied", "Screening", "Interview", "Offer", "Rejected", "Not for me", "Archived"]

# Applications still "in play" after being sent off.
ACTIVE_STATUSES = ["Applied", "Screening", "Interview", "Offer"]

SOURCES = ["LinkedIn", "Company website", "Recruiter", "Indeed", "Referral", "Job board", "Other"]


def order_sql(column: str) -> str:
    """SQL expression that sorts a status column by pipeline order rather than alphabetically."""
    cases = " ".join(f"WHEN '{s}' THEN {i}" for i, s in enumerate(STATUSES))
    return f"CASE {column} {cases} ELSE 99 END"
