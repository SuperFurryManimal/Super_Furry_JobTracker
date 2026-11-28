PY := .venv/bin/python

.PHONY: start setup backup seed clear-examples test autostart-on autostart-off autostart-status open

## make start            Start the app at http://localhost:5151 (sets itself up on first run)
start: setup
	@$(PY) app.py

## make setup            Create the local Python environment (re-creates it if broken, e.g. after moving laptops)
setup:
	@$(PY) -c "import flask, anthropic, keyring" 2>/dev/null || { \
		echo "Setting up Python environment (one-off)…"; rm -rf .venv; \
		python3 -m venv .venv && $(PY) -m pip install -q --upgrade pip && $(PY) -m pip install -q -r requirements.txt; }

## make backup           Write a timestamped zip to ./backups  (or: make backup TO=~/Dropbox/job-backups)
backup: setup
	@$(PY) -m tracker.backup $(TO)

## make seed             Add the example records
seed: setup
	@$(PY) -m tracker.seed

## make clear-examples   Remove the example records (your own records are untouched)
clear-examples: setup
	@$(PY) -m tracker.seed --clear

## make test             Run the automated end-to-end test
test: setup
	@$(PY) -m unittest discover -s tests -v

## make autostart-on     Start automatically (in the background) every time you log in
autostart-on: setup
	@scripts/autostart.sh install

## make autostart-off    Stop starting automatically
autostart-off:
	@scripts/autostart.sh uninstall

## make autostart-status Is the background app running?
autostart-status:
	@scripts/autostart.sh status

## make open             Open the app in your browser (Mac)
open:
	@open http://localhost:5151
