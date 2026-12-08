@echo off
chcp 65001 >nul
title Api AI Shop analysis (online)
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set SHOPCRM_ONLINE=1
echo.
echo   Api AI Shop analysis (online)
echo   Online: the PIN must be 8 or more characters. The link and a QR code show up below.
echo.
set /p SHOPCRM_PIN=  Enter PIN: 
if "%SHOPCRM_PIN%"=="" (echo   PIN is empty. & pause & exit /b 1)
if not defined NO_BROWSER start "" cmd /c "timeout /t 5 >nul & start http://localhost:8765"
echo   Keep this window open. Close it (or press Ctrl+C) to stop the program.
.venv\Scripts\python.exe -m shopcrm web --port 8765
pause
