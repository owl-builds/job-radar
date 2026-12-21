@echo off
setlocal
title Otklik v3.0.0
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Virtual environment not found. Please run start_setup.bat first.
    pause
    exit /b 1
)

echo === Running Otklik v3.0.0 ===
".venv\Scripts\python.exe" main.py %*
echo.
pause
