#!/bin/sh
# Read-only startup contract; does not check out, fetch, create containers or read secrets.
set -eu
root=$(git rev-parse --show-toplevel)
cd "$root"
if [ ! -f AGENTS.md ] || [ ! -f harness/START_HERE.md ]; then
    printf '%s\n' 'Stop: the current checkout does not contain the approved FactoriX instructions.' >&2
    exit 2
fi
printf 'Authoritative worktree: %s\n' "$root"
git --no-optional-locks status --short --branch
exec python3 -B -m harness status
