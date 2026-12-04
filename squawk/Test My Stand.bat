@echo off
rem Suga stand check for Windows. Double-click: tests this computer's Lemonade Stand and makes a report to send back.
title Pitcher - Test My Stand
cd /d "%~dp0"
where py >nul 2>nul && (py -3 -m squawk.suga & goto :end)
where python >nul 2>nul && (python -m squawk.suga & goto :end)
echo Python 3 is not installed. Opening the download page...
start https://www.python.org/downloads/windows/
:end
echo.
pause
