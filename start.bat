@echo off
title CreatorGap AI - by Sadiq
cd /d "%~dp0"
echo ============================================
echo   CreatorGap AI - by Sadiq
echo   Starting your creator research software...
echo ============================================
where python >nul 2>nul
if %errorlevel% neq 0 (
  echo [ERROR] Python was not found on this computer.
  echo Please install Python 3.10 or newer from https://www.python.org/downloads/
  echo IMPORTANT: tick "Add Python to PATH" during installation, then run start.bat again.
  pause
  exit /b 1
)
if not exist "venv\Scripts\python.exe" (
  echo First run: creating virtual environment...
  python -m venv venv
  if %errorlevel% neq 0 ( echo [ERROR] Could not create virtual environment. & pause & exit /b 1 )
)
if not exist "venv\Scripts\pip.exe" (
  echo The saved environment looks damaged ^(pip is missing^) - rebuilding it...
  rmdir /s /q venv
  python -m venv venv
  if %errorlevel% neq 0 ( echo [ERROR] Could not rebuild the virtual environment. & pause & exit /b 1 )
)
echo Installing / checking required packages...
echo (This can take a minute on the first run. If your connection drops,
echo  just run start.bat again - already-downloaded packages are kept.)
call "venv\Scripts\python.exe" -m pip install -q --retries 5 --timeout 60 --upgrade pip
if %errorlevel% neq 0 (
  echo [NOTE] Updating pip itself was interrupted - continuing with the current pip version.
)
call "venv\Scripts\pip.exe" install --retries 5 --timeout 60 -r requirements.txt
if %errorlevel% neq 0 (
  echo.
  echo [ERROR] Package download was interrupted - a package could not be downloaded completely.
  echo This is usually a temporary internet problem, or antivirus/firewall blocking the download.
  echo Please check your internet connection, temporarily allow Python in your antivirus/firewall,
  echo and then run start.bat again. Packages already downloaded are saved, so it will continue faster.
  pause
  exit /b 1
)
echo.
echo Starting CreatorGap AI...
echo Your browser will open AUTOMATICALLY in a few seconds.
echo You do NOT need to type any address yourself.
echo Keep this black window open while you use the app. Close it to stop the app.
"venv\Scripts\python.exe" app.py
pause
