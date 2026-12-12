#!/usr/bin/env bash
# See scripts/README.md for automated smoke and interactive use.
set -euo pipefail

if ! command -v python3 >/dev/null; then
    echo "native-run: Python 3 is required" >&2
    exit 1
fi
exec python3 "$(dirname "$0")/native_run.py" "$@"
