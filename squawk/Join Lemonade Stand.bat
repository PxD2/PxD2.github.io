@echo off
rem The Lemonade Stand: let this computer help the Squawk hub. Double-click this file.
rem Start Lemonade Server on this computer first. Type the stand code shown on the Squawk page.
title Join Lemonade Stand
cd /d "%~dp0"
where py >nul 2>nul && (py -3 -m squawk.stand join %* & goto :end)
where python >nul 2>nul && (python -m squawk.stand join %* & goto :end)
echo Python 3 is not installed. Opening the download page...
start https://www.python.org/downloads/windows/
:end
pause
