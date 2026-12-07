@echo off
REM CreatorGap AI updater — run automatically after you press
REM "Download & Install Update" inside the app. It waits for the app to
REM close, installs the staged update, then starts the app again.
title CreatorGap AI Updater
cd /d "%~dp0"
echo ============================================
echo   CreatorGap AI Updater
echo   Waiting for CreatorGap AI to close...
echo ============================================
:wait
powershell -NoProfile -Command "try { $c = New-Object System.Net.Sockets.TcpClient('127.0.0.1',5000); $c.Close(); exit 0 } catch { exit 1 }"
if %errorlevel%==0 (
  timeout /t 1 /nobreak >nul
  goto wait
)
echo Installing the update...
if exist "venv\Scripts\python.exe" (
  "venv\Scripts\python.exe" updater.py --apply
) else (
  python updater.py --apply
)
if %errorlevel% neq 0 (
  echo.
  echo [ERROR] The update could not be installed. Your previous version is untouched.
  echo Start CreatorGap AI again with start.bat and try again later.
  pause
  exit /b 1
)
echo.
echo Update installed. Starting CreatorGap AI...
start "" start.bat
exit /b 0
