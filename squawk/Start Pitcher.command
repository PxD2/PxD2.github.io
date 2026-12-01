#!/bin/bash
# Pitcher one-click start for macOS. Double-click this file.
cd "$(dirname "$0")"
if command -v python3 >/dev/null; then exec python3 -m squawk --open; fi
osascript -e 'display dialog "Python 3 is needed. Install it from python.org, then double-click Pitcher again." buttons {"OK"}'
open https://www.python.org/downloads/macos/
