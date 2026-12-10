#!/bin/sh
# harness/toolchain/prepare.sh — one-time dependency preparation for the offline sandbox.
#
# This is the ONLY step that uses the network. It pulls the pinned image digests, downloads the
# TypeScript compiler pinned in pins.env (version + SRI integrity from apps/web/package-lock.json),
# verifies the tarball's sha512 and publishes it to the toolchain state directory outside the
# checkout. Everything afterwards runs with --network none --pull=never.
#
# State layout, outside the checkout and keyed per worktree (see state-dir.sh):
#   ${HARNESS_STATE_DIR:-/srv/dangtai/iiot-platform/state}/<sha256(worktree)[:24]>/toolchain/MANIFEST.json
#   .../toolchain/node_modules/typescript/
# HARNESS_TOOLCHAIN_DIR overrides the toolchain directory itself.
#
# Preparation is idempotent for the same pin. Never delete or replace an existing cache.
# For a new pin, select a new private toolchain directory under the approved harness state.
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$HERE/pins.env"
REPO_ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)
# State outside the checkout, keyed per worktree; HARNESS_TOOLCHAIN_DIR overrides.
. "$HERE/state-dir.sh"
TARBALL="typescript-$PIN_TS_VERSION.tgz"

case "$REPO_ROOT|$CACHE_DIR" in
  *[[:space:]]*) echo "prepare.sh: paths must not contain whitespace" >&2; exit 64 ;;
esac

if ! command -v docker >/dev/null 2>&1; then
  echo "prepare.sh: docker is required" >&2
  exit 69
fi
if ! command -v tar >/dev/null 2>&1; then
  echo "prepare.sh: tar is required to unpack the compiler tarball" >&2
  exit 69
fi

# Images are pinned by digest; only this explicit step may pull them.
for image in "$PIN_NODE_IMAGE" "$PIN_PYTHON_IMAGE"; do
  if docker image inspect "$image" >/dev/null 2>&1; then
    echo "prepare.sh: $image present"
  else
    echo "prepare.sh: pulling $image (network)"
    docker pull "$image"
  fi
done

umask 077
mkdir -p "$CACHE_DIR"
if [ -e "$CACHE_DIR/MANIFEST.json" ] || [ -e "$CACHE_DIR/node_modules" ]; then
  if [ -f "$CACHE_DIR/MANIFEST.json" ] && [ -d "$CACHE_DIR/node_modules/typescript" ] &&
    "$HERE/run.sh" node /repo/harness/toolchain/prepare-verify.mjs matches "$PIN_TS_VERSION" "$PIN_TS_INTEGRITY"; then
      echo "prepare.sh: existing pinned compiler verified at $CACHE_DIR"
      exit 0
  fi
  echo 'prepare.sh: existing toolchain cache has a different pin or is incomplete; select a fresh private cache directory' >&2
  exit 78
fi
LOCK="$CACHE_DIR/.prepare-lock"
mkdir "$LOCK" || { echo 'prepare.sh: another preparation is running' >&2; exit 78; }
STAGE=$(mktemp -d "$CACHE_DIR/.prepare.XXXXXXXX") || { rmdir "$LOCK"; exit 1; }
trap 'rm -rf -- "$STAGE"; rmdir "$LOCK"' 0
mkdir -p "$STAGE/download" "$STAGE/node_modules/typescript"

echo "prepare.sh: downloading typescript@$PIN_TS_VERSION (network required for this step only)"
docker run --rm \
  --pull=never \
  --user "$(id -u):$(id -g)" \
  --workdir /stage \
  --tmpfs /tmp:rw,size=256m \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  -e HOME=/tmp \
  -e npm_config_cache=/tmp/npm-cache \
  -e npm_config_update_notifier=false \
  -e npm_config_fund=false \
  -e npm_config_audit=false \
  -e "PIN_TS_VERSION=$PIN_TS_VERSION" \
  -e "PIN_TS_TARBALL=$PIN_TS_TARBALL" \
  -e "PIN_TS_INTEGRITY=$PIN_TS_INTEGRITY" \
  -v "$STAGE:/stage:rw" \
  -v "$REPO_ROOT:/repo:ro" \
  "$PIN_NODE_IMAGE" sh -eu -c '
    cd /stage/download
    npm pack "typescript@$PIN_TS_VERSION" --silent
    node /repo/harness/toolchain/prepare-verify.mjs check "/stage/download/typescript-$PIN_TS_VERSION.tgz"
  '

echo "prepare.sh: extracting compiler"
tar -xzf "$STAGE/download/$TARBALL" -C "$STAGE/node_modules/typescript" --strip-components=1

echo "prepare.sh: recording manifest (offline)"
docker run --rm \
  --pull=never \
  --network none \
  --user "$(id -u):$(id -g)" \
  --workdir /stage \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  -e "PIN_TS_VERSION=$PIN_TS_VERSION" \
  -e "PIN_TS_TARBALL=$PIN_TS_TARBALL" \
  -e "PIN_TS_INTEGRITY=$PIN_TS_INTEGRITY" \
  -e "PIN_NODE_IMAGE=$PIN_NODE_IMAGE" \
  -e "PIN_PYTHON_IMAGE=$PIN_PYTHON_IMAGE" \
  -v "$STAGE:/stage:rw" \
  -v "$REPO_ROOT:/repo:ro" \
  "$PIN_NODE_IMAGE" node /repo/harness/toolchain/prepare-verify.mjs record \
    "/stage/download/$TARBALL" /stage/node_modules/typescript

echo "prepare.sh: publishing $CACHE_DIR"
mv "$STAGE/node_modules" "$CACHE_DIR/node_modules"
mv "$STAGE/MANIFEST.json" "$CACHE_DIR/MANIFEST.json"

echo "prepare.sh: smoke test under --network none --pull=never"
"$HERE/run.sh" node -e 'const ts = require(process.env.HARNESS_TYPESCRIPT); console.log("typescript " + ts.version + " reachable offline");'

echo "prepare.sh: manifest $CACHE_DIR/MANIFEST.json"
echo "prepare.sh: done; run $HERE/selftest.sh to verify the sandbox"
