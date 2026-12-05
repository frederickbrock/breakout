#!/usr/bin/env bash
# git fetch that serialises across worktrees and self-heals zero-byte objects.
# Usage: git-fetch-safe.sh [git fetch args...]   (same args as `git fetch`)
# Worktrees share one object store; concurrent/killed fetches can leave empty
# object files, after which every fetch fails ("object file ... is empty").
set -u
common=$(git rev-parse --git-common-dir) || exit 1
objdir="$common/objects"

fetch() { flock -w 120 "$common/fetch-safe.lock" git fetch "$@" 2>&1; }

out=$(fetch "$@"); rc=$?
if [ $rc -ne 0 ] && grep -qE 'is empty|corrupt or missing|bad object|did not send all necessary objects|invalid sha1 pointer' <<<"$out"; then
  empties=$(find "$objdir" -type f -empty 2>/dev/null)
  if [ -n "$empties" ]; then
    echo "git-fetch-safe: removing zero-byte objects and retrying:" >&2
    echo "$empties" >&2
    find "$objdir" -type f -empty -delete
    out=$(fetch "$@"); rc=$?
  fi
fi
[ -n "$out" ] && echo "$out"
[ $rc -ne 0 ] && echo "git-fetch-safe: fetch failed (exit $rc); not an empty-object problem or not healed — run 'git fsck --full'" >&2
exit $rc
