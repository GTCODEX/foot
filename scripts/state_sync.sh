#!/usr/bin/env bash
# Keep the training corpus on a dedicated `state` branch.
#
# Why a separate branch instead of committing gt.sqlite to main: the warehouse
# is ~1.6 MB and grows. Committing it to main every 10 minutes would add
# hundreds of MB of git history a day. Here the branch is always exactly ONE
# commit, amended and force-pushed each run, so storage stays flat while the
# data itself accumulates. main stays a clean code history.
#
#   scripts/state_sync.sh pull    # restore warehouse into the working tree
#   scripts/state_sync.sh push    # save working tree warehouse to the branch
#
# ORIGIN_URL overrides the remote (Actions passes an authenticated URL).
set -euo pipefail

BRANCH="${STATE_BRANCH:-state}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ORIGIN_URL="${ORIGIN_URL:-$(git -C "$ROOT" remote get-url origin)}"
FILES=(data/gt.sqlite data/leagues.json data/scan_state.json)

cd "$ROOT"

clone_state() {
  local tmp="$1"
  git clone -q --depth=1 --branch "$BRANCH" "$ORIGIN_URL" "$tmp" 2>/dev/null
}

case "${1:-}" in
  pull)
    tmp="$(mktemp -d)"
    if clone_state "$tmp"; then
      for f in "${FILES[@]}"; do
        [ -f "$tmp/$f" ] && cp -f "$tmp/$f" "$ROOT/$f" && echo "restored $f"
      done
    else
      echo "no '$BRANCH' branch yet - starting from whatever is local"
    fi
    rm -rf "$tmp"
    ;;

  push)
    tmp="$(mktemp -d)"
    if ! clone_state "$tmp"; then
      mkdir -p "$tmp"
      git -C "$tmp" init -q
      git -C "$tmp" remote add origin "$ORIGIN_URL"
      git -C "$tmp" checkout -q -b "$BRANCH"
    fi
    git -C "$tmp" config user.name "github-actions[bot]"
    git -C "$tmp" config user.email "41898282+github-actions[bot]@users.noreply.github.com"
    mkdir -p "$tmp/data"
    for f in "${FILES[@]}"; do
      [ -f "$ROOT/$f" ] && cp -f "$ROOT/$f" "$tmp/$f"
    done
    git -C "$tmp" add -A
    if git -C "$tmp" diff --cached --quiet; then
      echo "state unchanged, nothing to push"
    else
      ts="$(date -u +%FT%TZ)"
      if git -C "$tmp" rev-parse --verify HEAD >/dev/null 2>&1; then
        git -C "$tmp" commit -q --amend -m "state snapshot: $ts"
      else
        git -C "$tmp" commit -q -m "state snapshot: $ts"
      fi
      git -C "$tmp" push -q --force origin "HEAD:refs/heads/$BRANCH"
      echo "state pushed: $(git -C "$tmp" rev-parse --short HEAD)"
    fi
    rm -rf "$tmp"
    ;;

  *)
    echo "usage: $0 {pull|push}" >&2; exit 2 ;;
esac
