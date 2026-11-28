"""Where the app keeps its data.

Everything lives under one data folder. Run from the source code, that's ./data next to this
project. The packaged app (Job Tracker.exe) keeps it in your user folder instead, so replacing
the app with a newer version never touches your records:
  Windows: %LOCALAPPDATA%\\Job Tracker      Mac: ~/Library/Application Support/Job Tracker
Set JOBTRACKER_DATA to use another folder. Paths are worked out at runtime, so nothing absolute
is ever stored in the database.
"""
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 5151  # 5000 clashes with macOS AirPlay Receiver
PACKAGED = getattr(sys, "frozen", False)  # running as the bundled app, not from source


def _user_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Job Tracker"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Job Tracker"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "job-tracker"


def data_dir() -> Path:
    default = _user_data_dir() if PACKAGED else PROJECT_ROOT / "data"
    return Path(os.environ.get("JOBTRACKER_DATA", default)).resolve()


def db_path(data: Path) -> Path:
    return data / "tracker.db"


def attachments_dir(data: Path) -> Path:
    return data / "attachments"
