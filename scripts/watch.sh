#!/bin/bash
# Keep the whole loop running: predict -> outcomes -> ledger -> report every N minutes.
# Usage: bash scripts/watch.sh [interval_seconds]
cd "$(dirname "$0")/.." || exit 1
INT="${1:-900}"
mkdir -p logs
while true; do
  echo "=== $(date -u +%FT%TZ) cycle ===" >> logs/watch.log
  python3 src/harvester.py --backfill-from "$(python3 -c "import json;print(json.load(open('data/scan_state.json'))['next_id'])" 2>/dev/null || echo 78159600)" \
      --workers 6 --rate 5 --max-rate 9 >> logs/harvester.log 2>&1 &
  HPID=$!
  sleep 240
  python3 src/nightly.py --min-train 20 >> logs/watch.log 2>&1
  kill $HPID 2>/dev/null
  sleep "$INT"
done
