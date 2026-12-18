@echo off
title BeamLAN - Local Wi-Fi File Drop
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel% neq 0 (
    echo Python 3 was not found in PATH.
    echo Install Python 3.9+ from https://www.python.org/downloads/
    pause
    exit /b 1
)
python -m beamlan %*
pause
