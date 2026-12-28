#!/bin/sh
# Create (or locate) the task worktree. Never switch the canonical checkout.
set -eu
fail() { printf '%s\n' "$*" >&2; exit 1; }
[ "$#" = 1 ] || fail 'Usage: sh harness/ops/open-feature.sh TASK_ID'
id=$1
case "$id" in ''|[!a-zA-Z0-9]*|*[!a-zA-Z0-9_-]*) fail 'Invalid task ID';; esac
[ "${#id}" -le 64 ] || fail 'Invalid task ID'
root=$(git rev-parse --show-toplevel); cd "$root"
[ "$(git symbolic-ref --short HEAD)" = iiot-platform ] || fail 'Run from the canonical iiot-platform checkout'
[ "$(basename "$root")" = repo ] || fail 'Expected canonical VPS layout .../repo'
base=$(dirname "$root")/worktrees
[ ! -L "$base" ] || fail 'Worktree parent must not be a symlink'
branch=feature/$id; path=$base/$id
if [ -d "$path" ] && [ ! -L "$path" ] && git worktree list --porcelain | grep -Fxq "worktree $path"; then
    [ "$(git -C "$path" symbolic-ref --short HEAD)" = "$branch" ] || fail 'Existing worktree belongs to a different branch'
    printf '%s\n' "$path"; exit 0
fi
[ ! -e "$path" ] && [ ! -L "$path" ] || fail 'Refusing to reuse an unrelated path'
[ -z "$(git status --porcelain)" ] || fail 'Canonical checkout is dirty'
git fetch --no-tags origin iiot-platform
[ "$(git rev-parse HEAD)" = "$(git rev-parse FETCH_HEAD)" ] || fail 'Sync the clean iiot-platform checkout with verified remote iiot-platform before branching'
# Do not silently reuse an existing remote task branch or hide a failed lookup.
if git ls-remote --exit-code --heads origin "refs/heads/$branch" >/dev/null; then fail 'Remote task branch already exists: resume it'; else rc=$?; [ "$rc" = 2 ] || exit "$rc"; fi
mkdir -p "$base"
git worktree add -b "$branch" "$path" HEAD >&2
printf '%s\n' "$path"
