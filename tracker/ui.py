"""Look-and-feel preferences (home page layout, theme) and the role-track guess used to group jobs."""
import re

from . import settings

LAYOUTS = {
    "inbox": ("Today", "What needs doing now: closing dates, applications to chase, duplicates to tidy "
                       "and new saves to decide on."),
    "board": ("Board", "A column per stage. Drag a card to change its status, with optional rows by role track."),
    "split": ("Split view", "A compact list beside the selected record, so you can work through applications "
                            "without changing page."),
    "table": ("Table", "The original sortable, filterable table of every application."),
}

THEMES = {
    "classic": ("Classic", "The original look. Follows your computer’s light or dark mode."),
    "ledger": ("Ledger", "Warm paper colours, serif headings and a deep green accent."),
    "night": ("Night shift", "Always dark, with a teal accent, amber warnings and monospaced dates."),
    "signal": ("Signal", "Black and white with one orange accent, thick rules and square corners."),
    "calm": ("Calm", "Lavender background, rounded cards and a soft violet accent."),
    "harbour": ("Harbour", "Navy top bar over warm sand, coral buttons and Avenir Next."),
    "newsprint": ("Newsprint", "Black rules instead of boxes, Didot headlines, Charter text and one red."),
    "sage": ("Sage", "Pale greens, Optima and rounded, roomy cards."),
    "blueprint": ("Blueprint", "Always dark: drafting-table blue on grid paper, cyan and monospaced capitals."),
    "typewriter": ("Typewriter", "Warm paper, dashed rules, American Typewriter and an ink-blue accent."),
    "fjord": ("Fjord", "Cool grey-blues, lots of white space and Gill Sans capitals."),
    "plum": ("Plum", "Always dark: deep aubergine with pink highlights."),
    "clear": ("Clear", "High contrast: black on white, bigger text, underlined links and thick borders."),
    "terracotta": ("Terracotta", "Clay top bar, warm sand and Futura headings."),
    "graphite": ("Graphite", "Always dark and compact: smaller text, tighter rows and an amber accent."),
    "awooga": ("Awooga", "Message-board style: a navy header with a big bold wordmark, a grey page, square white cards "
                         "and navy titles and buttons."),
    "starbase": ("Starbase", "LCARS-style: a curved frame on black, pill buttons and condensed capitals. "
                             "Adds a Console button that keeps the app full screen."),
    "phosphor": ("Phosphor", "A monochrome green terminal: wireframe lines on a faint grid, glow and scanlines, all in SF Mono. "
                             "Adds a Console button that keeps the app full screen."),
    "heatwave": ("Heatwave", "Neon-coast sunset, inspired by GTA VI: violet-to-orange sky, glassy cards, "
                             "hot pink and aqua neon and heavy italic headings. "
                             "Adds a Console button that keeps the app full screen."),
}

# Themes that offer the fullscreen Console (see web.console and console.html).
CONSOLE_THEMES = ("starbase", "phosphor", "heatwave")

CHASE_CHOICES = (5, 7, 10, 14)

DEFAULTS = {"layout": "inbox", "theme": "classic", "board_lanes": True, "chase_days": 7}


def prefs(conn) -> dict:
    layout = settings.get(conn, "ui_layout", DEFAULTS["layout"])
    theme = settings.get(conn, "ui_theme", DEFAULTS["theme"])
    try:
        chase = int(settings.get(conn, "ui_chase_days", DEFAULTS["chase_days"]))
    except ValueError:
        chase = DEFAULTS["chase_days"]
    return {
        "layout": layout if layout in LAYOUTS else DEFAULTS["layout"],
        "theme": theme if theme in THEMES else DEFAULTS["theme"],
        "board_lanes": settings.get(conn, "ui_board_lanes", "1") == "1",
        "chase_days": chase if chase in CHASE_CHOICES else DEFAULTS["chase_days"],
    }


def save(conn, form) -> None:
    """Store whatever valid choices the settings form sent; anything unknown is ignored."""
    if form.get("layout") in LAYOUTS:
        settings.put(conn, "ui_layout", form["layout"])
    if form.get("theme") in THEMES:
        settings.put(conn, "ui_theme", form["theme"])
    if form.get("chase_days", "").isdigit() and int(form["chase_days"]) in CHASE_CHOICES:
        settings.put(conn, "ui_chase_days", form["chase_days"])
    if "board_lanes" in form:
        settings.put(conn, "ui_board_lanes", "1" if form["board_lanes"] == "1" else "0")


# --- Role tracks ------------------------------------------------------------
# A rough guess from the job title, first match wins. Used for the board's rows.

TRACKS = [
    ("cyber", "Cyber & GRC", re.compile(r"cyber|secur|\bc?grc\b|risk|governance|compliance|infosec|\bsoc\b|trust", re.I)),
    ("service", "Service delivery", re.compile(r"service|support|\bdesk\b|delivery manager|end user|\beuc\b", re.I)),
    ("it", "IT & projects", re.compile(r"\bit\b|project|infrastructure|technical|systems|network|cloud|devops|"
                                       r"engineer|developer|associate", re.I)),
]
OTHER_TRACK = ("other", "Other")
TRACK_LABELS = {key: label for key, label, _ in TRACKS} | {OTHER_TRACK[0]: OTHER_TRACK[1]}


def track_for(title: str) -> str:
    for key, _label, pattern in TRACKS:
        if pattern.search(title or ""):
            return key
    return OTHER_TRACK[0]
