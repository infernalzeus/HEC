@echo off
setlocal
cd /d "%~dp0"
set "APP=Home Entertainment Center"
if exist "_local\brand.cmd" call "_local\brand.cmd"
title %APP%
where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found. Opening the saved dashboard instead.
    if exist "private\Browse.html" start "" "private\Browse.html"
    pause
    exit /b 1
)
echo Starting %APP%. Keep this window open while you use it; close it to stop.
python shelf.py --serve
if errorlevel 1 (
    echo.
    echo The app stopped with an error ^(shown above^). Opening the saved dashboard instead.
    if exist "private\Browse.html" start "" "private\Browse.html"
    pause
)
