@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if exist ".venv\Scripts\python.exe" goto packages
py -3 -c "import sys; assert sys.version_info >= (3,11)" >nul 2>nul
if not errorlevel 1 (
  py -3 -m venv .venv
  goto packages
)
python -c "import sys; assert sys.version_info >= (3,11)" >nul 2>nul
if not errorlevel 1 (
  python -m venv .venv
  goto packages
)
echo Install Python 3.12 from python.org, then run this file again.
pause
exit /b 1
:packages
if not exist ".venv\Scripts\python.exe" goto failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
echo Boiler Control is ready. Open DEMO.cmd.
exit /b 0
:failed
echo Setup failed. See README.md.
pause
exit /b 1
