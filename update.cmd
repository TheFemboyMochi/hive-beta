@echo off
rem Update H.I.V.E. to the newest version. Double-click it.
rem Your .env, config.toml, memory (data\), User.md and personas are kept.
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONPATH=src
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.cmd first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 -m jarvis update
pause
