@echo off
setlocal

set "CHROME="
if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if defined ProgramW6432 if exist "%ProgramW6432%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramW6432%\Google\Chrome\Application\chrome.exe"
if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "CHROME=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
if not defined CHROME (
    echo Google Chrome was not found. Install Google Chrome to continue.
    exit /b 1
)

start "" "%CHROME%" --remote-debugging-port=9222 --user-data-dir="C:\GISOGD_Chrome_Profile" --no-first-run --no-default-browser-check
