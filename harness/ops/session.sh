#!/bin/sh
# Run on the approved VPS worktree, not on the Windows tool host.
set -eu
root=$(git rev-parse --show-toplevel)
cd "$root"
if [ ! -f AGENTS.md ] || [ ! -f harness/START_HERE.md ]; then
    printf '%s\n' 'This worktree does not contain FactoriX project rules.' >&2
    exit 2
fi
if [ "$#" -eq 0 ]; then
    printf '%s\n' 'Pass the installed AGENTS.md-aware coding client and its normal arguments.' >&2
    exit 2
fi
if ! command -v "$1" >/dev/null 2>&1; then
    printf 'Coding client not installed in this VPS environment: %s\n' "$1" >&2
    exit 2
fi
printf 'FactoriX worktree: %s (%s)\n' "$root" "$(git rev-parse --short HEAD)" >&2
printf '%s\n' 'Project entrypoint: AGENTS.md' >&2
exec "$@"
