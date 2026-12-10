# harness/toolchain/state-dir.sh — where the prepared toolchain lives (sourced, sets CACHE_DIR).
#
# State never lives inside the checkout. The layout follows harness/repo.py: an absolute worktree is
# keyed by sha256(path)[:24] under HARNESS_STATE_DIR (default /srv/dangtai/iiot-platform/state on the VPS),
# so two worktrees never share state:
#
#   <HARNESS_STATE_DIR>/<sha256(worktree)[:24]>/toolchain/{MANIFEST.json,node_modules/typescript}
#
# HARNESS_TOOLCHAIN_DIR overrides the whole directory, for a machine without /srv or for a shared
# cache; it must still be outside the checkout.
#
# Requires the caller to have set $HERE to harness/toolchain and $REPO_ROOT to the worktree root.
# shellcheck shell=sh

if [ -n "${HARNESS_TOOLCHAIN_DIR:-}" ]; then
  CACHE_DIR=$HARNESS_TOOLCHAIN_DIR
else
  STATE_ROOT=${HARNESS_STATE_DIR:-/srv/dangtai/iiot-platform/state}
  case "$STATE_ROOT" in
    /*) : ;;
    *) STATE_ROOT=$PWD/$STATE_ROOT ;;
  esac
  if ! command -v sha256sum >/dev/null 2>&1; then
    echo "toolchain: sha256sum is required to key the state directory (or set HARNESS_TOOLCHAIN_DIR)" >&2
    exit 69
  fi
  KEY=$(printf '%s' "$REPO_ROOT" | sha256sum | cut -c1-24)
  CACHE_DIR=$STATE_ROOT/$KEY/toolchain
fi

CACHE_DIR=$(realpath -m -- "$CACHE_DIR")
if [ -d /srv/dangtai/iiot-platform/state ]; then
  APPROVED=$(realpath -- /srv/dangtai/iiot-platform/state)
  case "$CACHE_DIR" in
    "$APPROVED"/*) : ;;
    *) echo 'toolchain: VPS cache must be inside the approved harness-state directory' >&2; exit 64 ;;
  esac
fi
case "$CACHE_DIR" in
  "$REPO_ROOT"|"$REPO_ROOT"/*)
    echo "toolchain: state directory must be outside the checkout (got $CACHE_DIR)" >&2
    exit 64 ;;
esac
