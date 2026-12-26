#!/bin/sh
cd "$(dirname "$0")" || exit 1
exec python3 main.py --open-run runs/20261226_221634_c64558
