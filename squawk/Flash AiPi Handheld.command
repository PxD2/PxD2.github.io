#!/bin/bash
# Pitcher: put an AiPi Lite handheld on Pitcher. Backs it up first; copies nothing from this Mac onto it.
cd "$(dirname "$0")" && python3 -m squawk.handheld flash "$@"
read -p "Press Enter to close"
