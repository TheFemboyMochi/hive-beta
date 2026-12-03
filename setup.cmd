@echo off
rem H.I.V.E. setup for Windows. Double-click it once.
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

set "PY="
where py >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>nul
  if not errorlevel 1 set "PY=python"
)
if not defined PY goto nopython
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
if errorlevel 1 goto nopython

echo Making a private Python environment in .venv ...
if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv
  if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -e .
if errorlevel 1 goto fail

if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo Done. Notepad opens your .env file: paste your API key there and save.
echo No key? Claude Code users can skip this: see the README.
echo Then double-click hive.cmd to start H.I.V.E.
start "" notepad ".env"
pause
exit /b 0

:nopython
echo H.I.V.E. needs Python 3.12 or newer.
echo Get it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
pause
exit /b 1

:fail
echo.
echo Setup did not finish. The messages above say why.
pause
exit /b 1
