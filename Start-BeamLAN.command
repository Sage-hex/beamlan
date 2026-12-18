#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then
  exec python3 -m beamlan "$@"
elif command -v python >/dev/null 2>&1; then
  exec python -m beamlan "$@"
else
  echo "Python 3 not found. Install Python 3.9+ from https://www.python.org/downloads/"
  exit 1
fi
