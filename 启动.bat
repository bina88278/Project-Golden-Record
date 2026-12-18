@echo off
title Voyager
cd /d "%~dp0"

set "PYW=%~dp0.venv\Scripts\pythonw.exe"
set "APP=%~dp0desktop.py"

rem if the app is already running, do nothing
netstat -ano | findstr /r /c:":5000 .*LISTENING" >nul 2>nul
if not errorlevel 1 exit /b

if not exist "%PYW%" goto noready

start "" "%PYW%" "%APP%"
exit /b

:noready
echo [ERROR] Python environment not found: %PYW%
echo Please make sure the Soundtrack folder is complete.
pause
exit /b 1
