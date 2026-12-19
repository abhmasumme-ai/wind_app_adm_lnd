@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM ─────────────────────────────────────────────────────────────
REM  Dark Mulling System — local launcher
REM
REM  Usage:
REM    run.bat             → silent launch (no console window)
REM    run.bat --console   → dev mode (console stays, shows logs)
REM    run.bat --rebuild   → force reinstall deps + reinstall chromium
REM ─────────────────────────────────────────────────────────────

set "CONSOLE_MODE=0"
set "FORCE_REBUILD=0"

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--console" (
    set "CONSOLE_MODE=1"
    shift
    goto parse_args
)
if /i "%~1"=="--rebuild" (
    set "FORCE_REBUILD=1"
    shift
    goto parse_args
)
if /i "%~1"=="-c" (
    set "CONSOLE_MODE=1"
    shift
    goto parse_args
)
echo Unknown argument: %~1
echo.
echo Usage:
echo   run.bat             silent launch
echo   run.bat --console   dev mode with console
echo   run.bat --rebuild   force reinstall deps
exit /b 2

:args_done

REM ── Check Python is available ──
where py >nul 2>&1
if errorlevel 1 (
    where python >nul 2>&1
    if errorlevel 1 (
        echo ERROR: Python 3.10+ is required but was not found in PATH.
        echo Install Python from https://www.python.org/downloads/
        pause
        exit /b 1
    )
    set "PY_CMD=python"
) else (
    set "PY_CMD=py -3"
)

REM ── Create venv on first run, or when --rebuild ──
if "%FORCE_REBUILD%"=="1" (
    if exist ".venv" (
        echo Removing existing virtual environment...
        rmdir /s /q ".venv"
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo Creating virtual environment...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo ERROR: Failed to create virtual environment.
        pause
        exit /b 1
    )
)

REM ── Install deps only if marker missing or --rebuild ──
if not exist ".venv\.bootstrap_done" goto do_install
if "%FORCE_REBUILD%"=="1" goto do_install
goto launch

:do_install
echo.
echo Installing Python dependencies ^(first run or after update^)...
call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip >nul 2>&1
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install requirements.
    pause
    exit /b 1
)

echo.
echo Installing Playwright Chromium ^(this may take a few minutes^)...
python -m playwright install chromium
if errorlevel 1 (
    echo ERROR: Failed to install Playwright Chromium.
    pause
    exit /b 1
)

REM Marker — used to skip pip install on subsequent runs.
REM Delete this file (or use run.bat --rebuild) to force reinstall.
echo done > ".venv\.bootstrap_done"

REM ── Verify pythonnet and winloop were actually installed ──
python -c "import pythonnet" >nul 2>&1
if errorlevel 1 (
    echo WARNING: pythonnet not importable — window icon may fail.
)
python -c "import winloop" >nul 2>&1
if errorlevel 1 (
    echo WARNING: winloop not importable — asyncio will use slower default loop.
)
goto launch

:launch
REM ── Launch desktop.py ──
if "%CONSOLE_MODE%"=="1" (
    echo.
    echo [dev mode] Launching with console attached...
    call ".venv\Scripts\activate.bat"
    python desktop.py
    echo.
    echo [dev mode] App exited with code %ERRORLEVEL%.
    pause
    exit /b %ERRORLEVEL%
)

REM Silent launch — no console window.
REM Start returns immediately, script exits; app keeps running.
start "" ".venv\Scripts\pythonw.exe" "%~dp0desktop.py"
exit /b 0