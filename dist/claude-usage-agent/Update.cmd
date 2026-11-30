@echo off
rem Update the Claude usage monitor agent to the latest version.
rem Keeps config.json and state\ (your settings and history).
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 agent\updater.py update
) else (
  python agent\updater.py update
)
echo.
pause
