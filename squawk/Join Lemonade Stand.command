#!/bin/sh
# The Lemonade Stand: let this Mac help the Squawk hub. Double-click this file.
cd "$(dirname "$0")" && exec python3 -m squawk.stand join "$@"
