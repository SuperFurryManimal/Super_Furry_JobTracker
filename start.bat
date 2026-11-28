@echo off
rem Job Tracker for Windows, run from the source code. Double-click to start.
rem Needs Python 3.9 or newer from python.org (tick "Add python.exe to PATH" when installing).
rem Most people should use the ready-made Job Tracker.exe download instead.
setlocal
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if exist "%PY%" (
  "%PY%" -c "import flask, anthropic, keyring" >nul 2>&1 && goto run
)

echo Setting up Job Tracker (one-off, takes a minute or two)...
where py >nul 2>&1 && (set "BASE=py -3") || (set "BASE=python")
%BASE% --version >nul 2>&1 || (
  echo.
  echo Python isn't installed. Get it from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during setup. Then run this again.
  pause
  exit /b 1
)
if exist .venv rmdir /s /q .venv
%BASE% -m venv .venv || (pause & exit /b 1)
"%PY%" -m pip install -q --upgrade pip
"%PY%" -m pip install -q -r requirements.txt || (pause & exit /b 1)

:run
"%PY%" launcher.py
if errorlevel 1 pause
