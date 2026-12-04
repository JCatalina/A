@echo off
setlocal
title A-QUANT MASTER (127.0.0.1:8000)

set "ROOT_DIR=%~dp0"
set "BACKEND_DIR=%ROOT_DIR%backend"
set "PORT=8000"
set "URL=http://127.0.0.1:%PORT%"
set "RELOAD_FLAG="
set "CHECK_ONLY=0"

if /i "%~1"=="--reload" set "RELOAD_FLAG=--reload"
if /i "%~1"=="--check" set "CHECK_ONLY=1"

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found in PATH. Please install Python 3.9+ first.
    pause
    exit /b 1
)

if not exist "%BACKEND_DIR%\app.py" (
    echo [ERROR] Backend entry not found: "%BACKEND_DIR%\app.py"
    pause
    exit /b 1
)

if "%CHECK_ONLY%"=="1" (
    echo [OK] Environment check passed: "%BACKEND_DIR%\app.py"
    exit /b 0
)

echo [1/3] Checking port %PORT%...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort %PORT% -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { if ($_ -gt 0) { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue } }"

echo [2/3] Will open browser when ready: %URL%
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for ($i=0; $i -lt 30; $i++) { Start-Sleep -Milliseconds 500; try { $c = New-Object Net.Sockets.TcpClient('127.0.0.1', %PORT%); $c.Close(); Start-Process '%URL%'; break } catch {} }"

echo [3/3] Starting A-QUANT MASTER on %URL% %RELOAD_FLAG% ...
echo       Press Ctrl+C to stop.
echo ------------------------------------------------------------

cd /d "%BACKEND_DIR%"
python -m uvicorn app:app --host 127.0.0.1 --port %PORT% %RELOAD_FLAG%

if errorlevel 1 (
    echo.
    echo [ERROR] Server exited unexpectedly. Check the log above.
    pause
)
endlocal
