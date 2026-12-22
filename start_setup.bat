@echo off
setlocal
title Otklik v4.2.0
chcp 65001 >nul
cd /d "%~dp0"

echo === Otklik v4.2.0 ===
set "SYS_PY="
where python >nul 2>&1
if not errorlevel 1 (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if not errorlevel 1 set "SYS_PY=python"
)
if not defined SYS_PY (
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
        if not errorlevel 1 set "SYS_PY=py -3"
    )
)
if not defined SYS_PY (
    echo [ERROR] Python 3.10+ not found in PATH. Install from https://www.python.org/downloads/
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating local virtual environment .venv...
    %SYS_PY% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv
        pause
        exit /b 1
    )
    echo Installing dependencies...
    ".venv\Scripts\python.exe" -m pip install -q --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies
        pause
        exit /b 1
    )
)

echo Opening Otklik in your browser...
".venv\Scripts\python.exe" main.py --gui
