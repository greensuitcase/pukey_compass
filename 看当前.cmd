@echo off
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" "看当前.py"
if errorlevel 1 echo.
pause
