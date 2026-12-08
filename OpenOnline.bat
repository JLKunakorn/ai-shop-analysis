@echo off
chcp 65001 >nul
title Api AI Shop analysis - online
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set SHOPCRM_ONLINE=1
if exist ".venv\Scripts\python.exe" goto checkmods
echo.
echo   First run: setting up. This needs internet and takes a few minutes.
where python >nul 2>nul
if errorlevel 1 goto nopython
python -m venv .venv
if errorlevel 1 goto failed

:checkmods
rem a .venv from an install that stopped halfway has no modules: check they import, not just that the folder exists
".venv\Scripts\python.exe" -c "import instagrapi" >nul 2>nul
if not errorlevel 1 goto ready
echo   Installing the modules the program needs. This needs internet and takes a few minutes.
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -c "import instagrapi" >nul 2>nul
if errorlevel 1 goto failed

:ready
echo.
echo   Api AI Shop analysis - online
echo   Online link: choose a PIN of 8 or more characters. The link and a QR code appear below.
echo.

:askpin
set "SHOPCRM_PIN="
set /p SHOPCRM_PIN=  Enter PIN: 
if not defined SHOPCRM_PIN goto askpin
set "PINCHK=%SHOPCRM_PIN%"
if "%PINCHK:~7,1%"=="" (
  echo   Online needs a PIN of 8 or more characters, so a stranger cannot guess it. Try again.
  goto askpin
)
if not defined NO_BROWSER start "" cmd /c "timeout /t 5 >nul & start http://localhost:8765"
echo   Keep this window open. Close it, or press Ctrl+C, to stop the program.
".venv\Scripts\python.exe" -m shopcrm web --port 8765
pause
exit /b 0

:nopython
echo   Python is not installed. Install it with:  winget install Python.Python.3.12
echo   then open this file again.
pause
exit /b 1

:failed
echo   Setup did not finish. Check the internet connection and open this file again.
pause
exit /b 1
