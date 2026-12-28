@echo off
setlocal
title A-QUANT MASTER - Shutdown

set "TARGET_PORT=8000"
if defined APP_PORT set "TARGET_PORT=%APP_PORT%"
if defined SERVER_PORT set "TARGET_PORT=%SERVER_PORT%"
if defined PORT set "TARGET_PORT=%PORT%"
set "PORT=%TARGET_PORT%"
set "NO_PAUSE=0"

:parse_args
if "%~1"=="" goto after_args
if /i "%~1"=="--no-pause" (
    set "NO_PAUSE=1"
) else (
    echo %~1| findstr /r "^[0-9][0-9]*$" >nul && set "PORT=%~1"
)
shift
goto parse_args

:after_args
echo [1/2] Checking processes listening on port %PORT%...
powershell -NoProfile -Command "$pids = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 }; if (-not $pids) { Write-Host '[INFO] No process is listening on port %PORT%.'; exit 0 }; foreach ($p in $pids) { Write-Host ('      Stopping PID ' + $p + ' (process tree)...'); cmd /c ('taskkill /PID ' + $p + ' /T /F >nul 2>&1'); if ($LASTEXITCODE -ne 0) { Stop-Process -Id $p -Force -ErrorAction SilentlyContinue } }; Start-Sleep -Milliseconds 300; Write-Host '[2/2] Verifying port %PORT% release...'; $left = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 }; if ($left) { Write-Host ('[WARN] Port %PORT% still in use by PID: ' + ($left -join ', ')); exit 1 } else { Write-Host '[OK] A-QUANT MASTER on port %PORT% stopped cleanly.' }"

if "%NO_PAUSE%"=="0" (
    echo.
    pause
)
endlocal
