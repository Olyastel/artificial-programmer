#!/bin/sh
cd "$(dirname "$0")" || exit 1
exec python3 main.py --open-run runs/20261226_215919_ca1c16 --model qwen2.5:1.5b
