#!/bin/sh
# The Lemonade Stand: let this Mac help the Pitcher hub. Double-click this file.
cd "$(dirname "$0")" && exec python3 -m squawk.stand join "$@"
