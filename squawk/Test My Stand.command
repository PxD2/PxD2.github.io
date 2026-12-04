#!/bin/sh
# Suga stand check for macOS. Double-click: tests this Mac's Lemonade Stand and makes a report to send back.
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then python3 -m squawk.suga; else echo "Python 3 is not installed: get it from python.org"; open https://www.python.org/downloads/macos/; fi
printf "\nPress Return to close."; read _
