"""Double-click start: run Job Tracker and open it in your browser.

This is what the packaged app (Job Tracker.exe on Windows) and the start scripts run. It keeps a
small window open while the app is running; closing that window stops the app.
If Job Tracker is already running, it just opens your browser at it.
"""
import os
import socket
import sys
import threading
import webbrowser
from urllib.request import urlopen

from tracker import config, create_app


def already_running(port: int) -> bool:
    """Is Job Tracker itself (not some other program) already answering on this port?"""
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
            return b"Job Tracker" in r.read(4096)
    except OSError:
        return False


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def pick_port(preferred: int) -> int:
    for port in range(preferred, preferred + 20):
        if port_free(port):
            return port
    raise SystemExit("Couldn't find a free port to run on. Restart your computer and try again.")


def main():
    preferred = int(os.environ.get("PORT", config.DEFAULT_PORT))
    if already_running(preferred):
        print("Job Tracker is already running. Opening it in your browser…")
        webbrowser.open(f"http://localhost:{preferred}")
        return
    port = pick_port(preferred)
    url = f"http://localhost:{port}"

    app = create_app()
    print()
    print("  Job Tracker is running at", url)
    print("  Your data is in:", app.config["DATA_DIR"])
    print()
    print("  Keep this window open while you use Job Tracker.")
    print("  Close it (or press Ctrl+C) to stop.")
    print(flush=True)
    if not os.environ.get("JOBTRACKER_NO_BROWSER"):
        threading.Timer(1.0, webbrowser.open, [url]).start()

    import logging
    logging.getLogger("werkzeug").setLevel(logging.WARNING)  # keep the window quiet: no line per request
    from werkzeug.serving import make_server
    # Bound to 127.0.0.1 only: the app is never reachable from other machines on your network.
    server = make_server("127.0.0.1", port, app, threaded=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code)
            if config.PACKAGED:
                input("Press Enter to close this window.")
        raise
    except Exception:
        import traceback
        traceback.print_exc()
        if config.PACKAGED:
            input("\nSomething went wrong (details above). Press Enter to close this window.")
        sys.exit(1)
