@echo off
setlocal
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
cd /d "%APP_DIR%"

if exist "%APP_DIR%\.venv\Scripts\pythonw.exe" goto check_deps

echo === Otklik v4.3.0 Desktop Setup ===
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

echo Creating local virtual environment .venv...
%SYS_PY% -m venv "%APP_DIR%\.venv"
if errorlevel 1 (
    echo [ERROR] Failed to create .venv
    pause
    exit /b 1
)

echo Installing dependencies from requirements.txt...
"%APP_DIR%\.venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check --no-input --upgrade pip
"%APP_DIR%\.venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check --no-input -r "%APP_DIR%\requirements.txt"
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies
    pause
    exit /b 1
)
copy /Y "%APP_DIR%\requirements.txt" "%APP_DIR%\.venv\.requirements.synced" >nul 2>&1

:check_deps
if not exist "%APP_DIR%\.venv\Scripts\pythonw.exe" (
    echo [ERROR] .venv\Scripts\pythonw.exe is missing.
    pause
    exit /b 1
)
if /I "%~1"=="--status" (
    "%APP_DIR%\.venv\Scripts\python.exe" "%APP_DIR%\launch_otklik.pyw" %*
    exit /b %ERRORLEVEL%
)
if /I "%~1"=="--stop" (
    "%APP_DIR%\.venv\Scripts\python.exe" "%APP_DIR%\launch_otklik.pyw" %*
    exit /b %ERRORLEVEL%
)

if not exist "%APP_DIR%\requirements.txt" goto launch_app
if not exist "%APP_DIR%\.venv\.requirements.synced" goto sync_deps
fc /b "%APP_DIR%\requirements.txt" "%APP_DIR%\.venv\.requirements.synced" >nul 2>&1
if not errorlevel 1 goto launch_app

:sync_deps
echo Updating dependencies from requirements.txt...
"%APP_DIR%\.venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check --no-input --timeout 15 --retries 1 -r "%APP_DIR%\requirements.txt" >nul 2>&1
if not errorlevel 1 copy /Y "%APP_DIR%\requirements.txt" "%APP_DIR%\.venv\.requirements.synced" >nul 2>&1

:launch_app
start "" "%APP_DIR%\.venv\Scripts\pythonw.exe" "%APP_DIR%\launch_otklik.pyw" %*
exit /b 0
