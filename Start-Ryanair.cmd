@echo off
setlocal
cd /d "%~dp0"
title Ryanair Digital Assistant
where py >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0start_windows.py"
    goto done
)
where python >nul 2>&1
if not errorlevel 1 (
    python "%~dp0start_windows.py"
    goto done
)
echo Python 3.10 or newer is required. Install Python from python.org, then reopen this file.
:done
echo.
pause
