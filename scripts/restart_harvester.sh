#!/bin/bash
# stop any running harvester (never matches this script's own shell)
for p in $(pgrep -f "python3 src/harvester.py"); do kill "$p" 2>/dev/null; done
sleep 2
cd "$(dirname "$0")/.." || exit 1
FROM="${1:-$(python3 -c "import json;print(json.load(open('data/scan_state.json'))['next_id'])" 2>/dev/null || echo 78169200)}"
nohup python3 src/harvester.py --backfill-from "$FROM" --workers 6 --rate 5 --max-rate 9 >> data/harvester.log 2>&1 &
echo "harvester started from $FROM (pid $!)"
