#!/usr/bin/env bash
cd "$(dirname "$(realpath "$0")")" || exit 1
exec python3 codex_sync.py "$@"
