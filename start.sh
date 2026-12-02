#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
case "${1:-start}" in
  start) docker compose up --build --wait ;;
  stop) docker compose stop ;;
  *) printf 'Usage: %s [stop]\n' "$0" >&2; exit 2 ;;
esac
