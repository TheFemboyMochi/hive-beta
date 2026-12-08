@echo off
rem Start H.I.V.E. on Windows.
rem   hive.cmd          the app window (Edge or Chrome app mode, or your browser)
rem   hive.cmd text     chat in this terminal
rem   hive.cmd serve    just the server, open http://127.0.0.1:8777 yourself
rem   hive.cmd update   download the newest version (keeps your settings)
setlocal
set "HIVE_CWD=%CD%"
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONPATH=src
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.cmd first.
  pause
  exit /b 1
)
if /i "%~1"=="update" (
  ".venv\Scripts\python.exe" -X utf8 -m jarvis update
  pause
  exit /b
)
set "MODE=window"
if /i "%~1"=="text" set "MODE=run --text"
if /i "%~1"=="serve" set "MODE=serve"
".venv\Scripts\python.exe" -X utf8 -m jarvis %MODE% --dir "%HIVE_CWD%"
if errorlevel 1 pause
