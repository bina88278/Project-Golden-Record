@echo off
echo Stopping Soundtrack ...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :5000 ^| findstr LISTENING') do taskkill /f /pid %%a >nul 2>nul
echo Stopped.
ping -n 3 127.0.0.1 >nul