@echo off
REM agent-monitor.bat -- double-click launcher for `alv serve` (live dashboard).
REM
REM Usage:
REM   agent-monitor.bat [project-log-dir]
REM
REM With no argument, picks the most recently modified project directory
REM under %USERPROFILE%\.claude\projects (Claude Code's per-project
REM transcript layout), so a plain double-click follows this machine's
REM most recently active project. Pass a directory explicitly to pin one
REM (e.g. in a Desktop shortcut's "Target" field).
REM
REM Resolves the venv Python relative to this script's own location
REM (%~dp0..\.venv\Scripts\python.exe), not a hardcoded absolute path, so
REM this keeps working if the repo is cloned to a different location.

setlocal

set "SCRIPT_DIR=%~dp0"
set "VENV_PYTHON=%SCRIPT_DIR%..\.venv\Scripts\python.exe"
set "PROJECTS_ROOT=%USERPROFILE%\.claude\projects"
set "LOG_DIR=%~1"

if not exist "%VENV_PYTHON%" (
    echo [agent-monitor] venv not found at "%VENV_PYTHON%".
    echo [agent-monitor] Run: python -m venv .venv ^&^& .venv\Scripts\pip install -e .
    pause
    exit /b 1
)

if not "%LOG_DIR%"=="" goto :run

if not exist "%PROJECTS_ROOT%" (
    echo [agent-monitor] No log directory given and "%PROJECTS_ROOT%" does not exist.
    echo [agent-monitor] Usage: agent-monitor.bat ^<project-log-dir^>
    pause
    exit /b 1
)

for /f "delims=" %%D in ('dir /b /ad /o-d "%PROJECTS_ROOT%"') do (
    set "LOG_DIR=%PROJECTS_ROOT%\%%D"
    goto :run
)

echo [agent-monitor] No project directories found under "%PROJECTS_ROOT%".
echo [agent-monitor] Usage: agent-monitor.bat ^<project-log-dir^>
pause
exit /b 1

:run
echo [agent-monitor] Starting live dashboard for: %LOG_DIR%
echo [agent-monitor] Close this window or press Ctrl+C to stop.
echo.

"%VENV_PYTHON%" -m agent_log_verifier.cli serve "%LOG_DIR%"

endlocal
