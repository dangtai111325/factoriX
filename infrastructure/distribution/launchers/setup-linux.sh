#!/usr/bin/env bash
set -euo pipefail
package_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
binary="$package_dir/bin/factorixctl-linux-amd64"
if [[ ! -f "$binary" || -L "$binary" || -L "$package_dir/bin" ]]; then
    printf '%s\n' 'FactoriX executable is missing or not a regular package file.' >&2
    exit 2
fi
if [[ ! -x "$binary" ]]; then chmod u+x -- "$binary"; fi
exec "$binary" "$@"
