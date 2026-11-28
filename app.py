"""Start the Job Tracker: `make start` (or `.venv/bin/python app.py`), then open http://localhost:5151"""
import argparse
import os

from tracker import config, create_app


def main():
    parser = argparse.ArgumentParser(description="Job Tracker")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", config.DEFAULT_PORT)))
    parser.add_argument("--no-seed", action="store_true", help="don't add example records to a new database")
    args = parser.parse_args()

    app = create_app(seed_if_new=not args.no_seed)
    print(f"\n  Job Tracker running at  http://localhost:{args.port}")
    print(f"  Data folder:            {app.config['DATA_DIR']}")
    print("  Press Ctrl+C to stop.\n")
    # Bound to 127.0.0.1 only: the app is never reachable from other machines on your network.
    app.run(host="127.0.0.1", port=args.port, debug=False)


if __name__ == "__main__":
    main()
