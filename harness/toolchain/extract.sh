#!/bin/sh
# harness/toolchain/extract.sh — TypeScript/JavaScript structure index for the whole checkout.
#
#   harness/toolchain/extract.sh [PATH ...]     (default: apps/web/src)
#
# Runs both steps in the offline sandbox: request.mjs expands the paths, ts_index.mjs returns the
# JSON contract on stdout. Nothing is written to the repository; redirect to a file if needed.
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ $# -eq 0 ]; then
  set -- apps/web/src
fi

request=$("$HERE/run.sh" node /repo/harness/toolchain/request.mjs "$@")
printf '%s' "$request" | "$HERE/run.sh" node /repo/harness/extract/ts_index.mjs
