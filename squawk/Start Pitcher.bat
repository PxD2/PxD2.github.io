@echo off
rem Pitcher one-click start for Windows. Double-click this file.
title Pitcher
cd /d "%~dp0"
where py >nul 2>nul && (py -3 -m squawk --open & goto :end)
where python >nul 2>nul && (python -m squawk --open & goto :end)
echo Python 3 is not installed. Opening the download page...
start https://www.python.org/downloads/windows/
pause
:end
