#!/usr/bin/env bash
# Query fpl.db.  ./sql "SELECT ..."   |   ./sql  (interactive shell)
set -euo pipefail
cd "$(dirname "$0")"
[ -f fpl.db ] || { echo "no fpl.db -- run ./weekly data" >&2; exit 1; }
if [ $# -eq 0 ]; then
  exec sqlite3 -column -header fpl.db
fi
exec sqlite3 -column -header fpl.db "$@"
