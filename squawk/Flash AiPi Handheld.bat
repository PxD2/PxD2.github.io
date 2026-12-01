@echo off
rem Squawk: put an AiPi Lite handheld on Squawk. Plug it in with USB-C, then double-click this file.
rem It backs up the whole handheld first and asks before writing. Nothing from this computer (no Wi-Fi, no
rem password) is copied: the handheld's owner sets their own Wi-Fi in its setup hotspot afterwards.
title Flash AiPi Handheld for Squawk
cd /d "%~dp0"
where py >nul 2>nul && (py -3 -m squawk.handheld flash %* & goto :end)
where python >nul 2>nul && (python -m squawk.handheld flash %* & goto :end)
echo Python 3 is not installed. Opening the download page...
start https://www.python.org/downloads/windows/
:end
pause
