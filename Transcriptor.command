#!/bin/bash
set -e
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then ./setup-macos.command; fi
exec ./run.sh "$@"
