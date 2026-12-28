#!/usr/bin/env bash
# The 24/7 driver for a machine SportyBet will actually talk to.
#
# GitHub-hosted runners get HTTP 403 from SportyBet's edge (Azure datacenter
# IPs are filtered), so collection has to happen from a residential/mobile
# connection. This loop does the collecting and the training locally, and pushes
# the warehouse to the `state` branch after every cycle - so the corpus survives
# reboots, crashes and closed laptops, and GitHub remains the durable record.
#
#   ./scripts/run_local.sh                 # run forever
#   ./scripts/run_local.sh --iterations 2  # bounded run, for testing
#   ./scripts/run_local.sh --dry-run       # do the work, skip the git push
#
# Schedule on Linux/macOS:
#   @reboot  cd ~/foot && nohup ./scripts/run_local.sh >> logs/local.log 2>&1 &
# On Windows, register it in Task Scheduler ("At startup", runs the bash script
# through Git Bash or WSL).
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p logs data

INTERVAL="${INTERVAL:-600}"        # seconds between harvest passes (10 min)
TRAIN_EVERY="${TRAIN_EVERY:-18}"   # train once per N cycles (~3 h)
ITERATIONS=0
DRY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --iterations) ITERATIONS="${2:-0}"; shift 2 ;;
    --dry-run)    DRY=1; shift ;;
    --interval)   INTERVAL="${2:-600}"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*"; }
push_state() {
  if [ "$DRY" = "1" ]; then log "dry-run: skipping state push"; return 0; fi
  if bash scripts/state_sync.sh push >>logs/state.log 2>&1; then
    log "state pushed"
  else
    log "state push FAILED (see logs/state.log) - corpus is still local"
  fi
}

log "driver start: interval=${INTERVAL}s train_every=${TRAIN_EVERY} iterations=${ITERATIONS:-forever}"
i=0
while :; do
  i=$((i+1))
  log "cycle $i: harvest"
  python3 src/harvester.py --once --backfill-rounds 1 --workers 6 --rate 5 --max-rate 9 \
    >>logs/harvest.log 2>&1
  log "cycle $i: harvest exit=$? $(tail -1 logs/harvest.log 2>/dev/null | cut -c1-140)"
  push_state

  if [ $((i % TRAIN_EVERY)) -eq 0 ]; then
    log "cycle $i: training (full, online)"
    if timeout 3600 python3 src/nightly.py --min-train 20 >>logs/nightly.log 2>&1; then
      log "cycle $i: training ok"
      if [ "$DRY" != "1" ]; then
        git add reports/ docs/ >/dev/null 2>&1
        git diff --cached --quiet || {
          git -c user.name="state-bot" -c user.email="bot@local" \
              commit -q -m "nightly: refit + reports $(date -u +%FT%TZ)"
          git push -q origin HEAD:main 2>>logs/state.log && log "reports committed to main" \
            || log "report commit failed"
        }
      fi
    else
      log "cycle $i: training FAILED (see logs/nightly.log)"
    fi
    push_state
  fi

  if [ "$ITERATIONS" != "0" ] && [ "$i" -ge "$ITERATIONS" ]; then
    log "reached $ITERATIONS iteration(s), exiting"; break
  fi
  sleep "$INTERVAL"
done
