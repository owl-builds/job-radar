@echo off
setlocal
cd /d "%~dp0"

echo === Universal AI Job Radar v2.1 - First-Time Setup ===
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python 3.10+ not found in PATH. Install from https://www.python.org/downloads/
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating local virtual environment .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv
        pause
        exit /b 1
    )
)

echo Installing dependencies...
".venv\Scripts\python.exe" -m pip install -q --upgrade pip
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies
    pause
    exit /b 1
)

echo Starting interactive setup wizard...
".venv\Scripts\python.exe" main.py --setup
echo.
echo Setup finished. You can now run run_radar.bat
pause
