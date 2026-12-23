@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Recording every 1.5s. Frames -> _dev\out\watch\
echo Table -> _dev\out\experiment.log
echo Close this window to stop.
".venv\Scripts\python.exe" "_dev\watch.py"
pause
