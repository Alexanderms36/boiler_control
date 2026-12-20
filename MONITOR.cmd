@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
if not exist ".venv\Scripts\python.exe" (
  call SETUP.cmd
  if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" run.py monitor --open
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
