@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0cockpit"
title Trading Cockpit - QUOTE TEST (port 8798)
REM Keep this file ASCII-only: messages in Chinese are printed by cockpit\launch.py
python -c "import sys; sys.exit(0 if sys.maxsize > 2**32 else 1)" >nul 2>nul
if errorlevel 1 (
  type no_python.txt
  start "" https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
:run
python launch.py --test
if %errorlevel%==11 exit /b 0
if %errorlevel%==10 (
  set TEST_DASH_RESTARTED=1
  goto run
)
pause
