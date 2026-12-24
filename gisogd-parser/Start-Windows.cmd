@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv
    if errorlevel 1 goto error
)
if not exist ".venv\installed-requirements" goto install
fc /b requirements.txt ".venv\installed-requirements" >nul
if errorlevel 1 goto install
goto run
:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto error
copy /y requirements.txt ".venv\installed-requirements" >nul
:run
if not "%~1"=="" goto cli
".venv\Scripts\python.exe" windows_shortcut.py
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto error
exit /b 0
:cli
".venv\Scripts\python.exe" cli.py %*
exit /b %errorlevel%
:error
echo Install Python 3.12 from python.org for your architecture and retry.
pause
exit /b 1
