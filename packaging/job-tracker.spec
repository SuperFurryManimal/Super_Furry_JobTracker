# PyInstaller recipe for the double-click app.
#   pip install -r requirements-build.txt
#   pyinstaller packaging/job-tracker.spec
# Output: dist/Job Tracker/  (Job Tracker.exe on Windows, plus an _internal folder it needs).
# Windows builds run on GitHub Actions: .github/workflows/build-windows.yml
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
ICON = ROOT / "packaging" / "job-tracker.ico"

a = Analysis(
    [str(ROOT / "launcher.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "tracker" / d), f"tracker/{d}") for d in ("templates", "static", "migrations")],
    # keyring finds its backends at runtime, so name them; the tracker package is imported by name too.
    hiddenimports=collect_submodules("keyring.backends") + collect_submodules("tracker"),
    excludes=["tkinter", "test", "unittest.test"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Job Tracker",
    console=True,  # the small window that says the app is running; closing it stops the app
    icon=str(ICON) if ICON.exists() and sys.platform == "win32" else None,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Job Tracker", upx=False)
