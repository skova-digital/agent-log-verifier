@echo off
REM agent-monitor.bat -- double-click launcher for `alv serve` (live dashboard).
REM
REM Coordinator request (2026-07-11 live-mode request): a desktop-shortcut-
REM able .bat so the operator (repo owner) can start the live dashboard
REM without opening PowerShell. Double-clicking this file (or a shortcut
REM to it placed on the Desktop) starts `alv serve` against the default
REM Claude Code project log directory below and opens the dashboard in the
REM default browser; closing this console window (or Ctrl+C) stops the
REM server.
REM
REM Resolves the venv Python relative to this script's own location
REM (%~dp0..\.venv\Scripts\python.exe), not a hardcoded absolute path, so
REM this keeps working if the repo is ever cloned to a different location.

setlocal

set "SCRIPT_DIR=%~dp0"
set "VENV_PYTHON=%SCRIPT_DIR%..\.venv\Scripts\python.exe"
set "DEFAULT_LOG_DIR=C:\Users\Kujara\.claude\projects\F--dev-skova-digital"

if not exist "%VENV_PYTHON%" (
    echo [agent-monitor] venv not found at "%VENV_PYTHON%".
    echo [agent-monitor] Run: python -m venv .venv ^&^& .venv\Scripts\pip install -e .
    pause
    exit /b 1
)

echo [agent-monitor] Starting live dashboard for: %DEFAULT_LOG_DIR%
echo [agent-monitor] Close this window or press Ctrl+C to stop.
echo.

"%VENV_PYTHON%" -m agent_log_verifier.cli serve "%DEFAULT_LOG_DIR%"

endlocal
