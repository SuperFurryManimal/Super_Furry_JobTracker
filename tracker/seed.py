"""Example records so the app isn't empty on first run.

`python -m tracker.seed`         add the examples
`python -m tracker.seed --clear` remove them (only records flagged as examples are touched)
"""
import sys
from datetime import date, timedelta

from . import attachments, config, contacts, db, records


def _d(days_ago: int) -> str:
    return (date.today() - timedelta(days=days_ago)).isoformat()


EXAMPLES = [
    {
        "fields": {
            "title": "Senior Product Designer",
            "company": "Northwind Studio",
            "location": "London (hybrid, 2 days in office)",
            "salary": "£65,000 – £75,000",
            "source": "LinkedIn",
            "advert_url": "https://example.com/jobs/northwind-senior-product-designer",
            "notes": "Strong match on design systems work. Ask about team size and research budget.",
            "job_description": (
                "About the role\n"
                "Northwind Studio is looking for a Senior Product Designer to lead design across our "
                "booking platform. You'll own end-to-end flows, from discovery and user research through "
                "to polished UI, working closely with product and engineering.\n\n"
                "What you'll do\n"
                "- Lead design for two cross-functional squads\n"
                "- Evolve and maintain our Figma design system\n"
                "- Run usability testing and turn insights into clear recommendations\n"
                "- Mentor mid-level designers\n\n"
                "What we're looking for\n"
                "- 5+ years in product design, ideally B2C\n"
                "- A portfolio showing shipped work and your process\n"
                "- Comfort presenting to senior stakeholders\n\n"
                "Benefits: 28 days holiday, private healthcare, £1,500 learning budget."
            ),
        },
        "added": 24,
        "history": [("Saved", 24, ""), ("Applied", 22, "Applied via LinkedIn Easy Apply + portfolio link"),
                    ("Screening", 15, "30 min call with Priya"), ("Interview", 6, "Portfolio review with Head of Design")],
        "deadline": 10,  # days from now (negative = past)
        "contacts": [{"name": "Priya Shah", "role": "Talent Partner", "email": "priya.shah@example.com",
                      "notes": "Screening call went well. Salary band confirmed up to £75k. Next step is a 1h portfolio review."}],
        "files": [("CV — tailored for Northwind", "CV_Northwind.txt",
                   "Jane Doe — Senior Product Designer\n\nExample CV tailored for Northwind Studio.\n"),
                  ("Cover letter v2", "Cover_letter_Northwind_v2.txt",
                   "Dear Northwind team,\n\nExample cover letter text.\n")],
        "links": [("Portfolio", "https://example.com/portfolio")],
    },
    {
        "fields": {
            "title": "Backend Engineer (Python)",
            "company": "Harbour Analytics",
            "location": "Remote (UK)",
            "salary": "£70,000",
            "source": "Company website",
            "advert_url": "https://example.com/careers/harbour-backend-engineer",
            "notes": "Uses FastAPI + Postgres. Take-home test likely.",
            "job_description": (
                "Harbour Analytics helps ports and logistics firms understand their data. We're hiring a "
                "Backend Engineer to build reliable APIs and data pipelines.\n\n"
                "You'll work with Python, FastAPI, PostgreSQL and AWS. Experience with event-driven "
                "systems is a plus. We value clear writing, testing and pragmatic engineering."
            ),
        },
        "added": 9,
        "history": [("Saved", 9, ""), ("Applied", 7, "")],
        "deadline": None,
        "contacts": [],
        "files": [("CV — backend focus", "CV_Harbour.txt", "Example CV with backend focus.\n")],
        "links": [],
    },
    {
        "fields": {
            "title": "Data Analyst",
            "company": "Fenwick & Co",
            "location": "Manchester",
            "salary": "£42k – £48k",
            "source": "Recruiter",
            "advert_url": "",
            "notes": "Recruiter said the client went with an internal candidate.",
            "job_description": "Data Analyst for a retail group. SQL, Tableau and stakeholder reporting.",
        },
        "added": 40,
        "history": [("Saved", 40, ""), ("Applied", 39, ""), ("Screening", 33, ""), ("Rejected", 27, "Internal hire")],
        "deadline": None,
        "contacts": [{"name": "Tom Okafor", "role": "Recruiter, Brightpath Recruitment", "email": "tom@example.com",
                      "phone": "07700 900123", "notes": "Happy to put me forward for similar roles."}],
        "files": [],
        "links": [],
    },
    {
        "fields": {
            "title": "Engineering Manager",
            "company": "Brightline Health",
            "location": "Bristol",
            "salary": "",
            "source": "Referral",
            "advert_url": "https://example.com/brightline/em",
            "notes": "Referred by Sam. Need to tailor CV toward people leadership before applying.",
            "job_description": "Lead a team of 6 engineers building patient-facing apps.",
        },
        "added": 2,
        "history": [("Saved", 2, "")],
        "deadline": 5,
        "contacts": [],
        "files": [],
        "links": [],
    },
]


def seed(conn, data) -> int:
    for ex in EXAMPLES:
        fields = dict(ex["fields"])
        if ex["deadline"] is not None:
            fields["deadline"] = _d(-ex["deadline"])
        first_status, first_ago, _ = ex["history"][0]
        app_id = records.create(conn, fields, status=first_status, status_date=_d(first_ago),
                                added_at=f"{_d(ex['added'])} 09:30:00", is_example=True)
        for status, ago, note in ex["history"][1:]:
            records.change_status(conn, app_id, status, _d(ago), note)
        for c in ex["contacts"]:
            contacts.add(conn, app_id, c)
        app = records.get(conn, app_id)
        for label, name, text in ex["files"]:
            attachments.save_file(conn, data, app, name, label, lambda p, t=text: p.write_text(t, encoding="utf-8"))
        for label, url in ex["links"]:
            attachments.add_link(conn, app_id, label, url)
    conn.commit()
    return len(EXAMPLES)


def clear(conn, data) -> int:
    ids = [r[0] for r in conn.execute("SELECT id FROM applications WHERE is_example = 1")]
    for app_id in ids:
        records.delete_forever(conn, app_id)
        attachments.delete_files_for(data, app_id)
    conn.commit()
    return len(ids)


def main(argv):
    data = config.data_dir()
    db.init_db(config.db_path(data))
    conn = db.connect(config.db_path(data))
    try:
        if "--clear" in argv:
            print(f"Removed {clear(conn, data)} example record(s).")
        else:
            print(f"Added {seed(conn, data)} example records.")
    finally:
        conn.close()


if __name__ == "__main__":
    main(sys.argv)
