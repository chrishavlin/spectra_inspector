@echo off
rem Stop the backend and frontend started by start_uv_local.bat, however they
rem were started.
rem
rem 1. Copies started from this desktop session are matched by the window title
rem    start_uv_local.bat gave them. taskkill prints "No tasks running with the
rem    specified criteria" if there are none.
rem 2. From an administrator prompt, copies in any session, including one the
rem    boot-time scheduled task started in session 0, are matched by their
rem    command line (scripts\uv_local_stop.ps1). Without elevation Windows hides
rem    those command lines and the search silently finds nothing, so it is
rem    skipped with a warning instead.
rem 3. Finally, whatever still listens on port 8000 or 8050 is printed. The
rem    script exits 1 if anything still listens or could not be stopped.

setlocal

rem %~dp0 is this script's directory, with a trailing backslash.
set "REPO_ROOT=%~dp0"
set "STATUS=0"

taskkill /fi "WINDOWTITLE eq spectra-inspector-frontend*" /t /f
taskkill /fi "WINDOWTITLE eq spectra-inspector-server*" /t /f

rem REPO_ROOT goes to powershell with a "." appended, so the backslash that ends
rem it does not escape the closing quote.
net session >nul 2>&1
if errorlevel 1 (
    echo.
    echo Warning: not running as administrator. Only copies started from this
    echo desktop session were stopped. A copy started by the scheduled task runs
    echo in session 0 and can only be stopped from an administrator prompt.
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%REPO_ROOT%scripts\uv_local_stop.ps1" -RepoRoot "%REPO_ROOT%."
    if errorlevel 1 set "STATUS=1"
)

echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%REPO_ROOT%scripts\uv_local_ports.ps1" -Purpose stop
if errorlevel 1 set "STATUS=1"

exit /b %STATUS%
