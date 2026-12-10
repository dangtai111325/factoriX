#!/bin/sh
# harness/toolchain/run.sh — run one command inside the isolated, offline harness sandbox.
#
#   run.sh [--image node|python] [--] COMMAND [ARG...]
#
# Guarantees (see README.md):
#   * no network (docker --network none)
#   * no host environment: only HOME and HARNESS_ROOT are set, plus HARNESS_TYPESCRIPT for node
#   * no host mounts except the checkout (read-only, /repo) and the prepared toolchain cache
#     (read-only, /toolchain); the Docker socket and any production path are never mounted
#   * read-only root filesystem, no capabilities, non-root uid, bounded memory/pids
#   * image pinned by digest and --pull=never, so an offline run can never reach a registry
set -efu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$HERE/pins.env"
REPO_ROOT=$(CDPATH= cd -- "$HERE/../.." && pwd)
# Toolchain state lives outside the checkout; state-dir.sh derives it per worktree.
. "$HERE/state-dir.sh"

IMAGE_KIND=node

while [ $# -gt 0 ]; do
  case "$1" in
    --image) IMAGE_KIND=${2:-}; shift 2 ;;
    --) shift; break ;;
    *) break ;;
  esac
done

if [ $# -eq 0 ]; then
  echo "usage: run.sh [--image node|python] [--] COMMAND [ARG...]" >&2
  exit 64
fi

case "$IMAGE_KIND" in
  node) IMAGE=$PIN_NODE_IMAGE ;;
  python) IMAGE=$PIN_PYTHON_IMAGE ;;
  *) echo "run.sh: unknown --image '$IMAGE_KIND' (expected node or python)" >&2; exit 64 ;;
esac

# $OPTS is intentionally word-split when passed to docker run, so no option may contain
# whitespace: refuse those paths rather than mis-quoting them.
case "$REPO_ROOT|$CACHE_DIR" in
  *[[:space:]]*) echo "run.sh: repository and toolchain paths must not contain whitespace" >&2; exit 64 ;;
esac

if [ "$IMAGE_KIND" = node ] && [ ! -d "$CACHE_DIR/node_modules/typescript" ]; then
  echo "run.sh: toolchain not prepared at $CACHE_DIR; run $HERE/prepare.sh first" >&2
  exit 78
fi

# Only explicit -e assignments reach the container. --env-file and bare `-e NAME` (host
# passthrough) are avoided on purpose so credentials in the operator's shell cannot leak in.
OPTS="--rm --init --pull=never --network none --read-only"
OPTS="$OPTS --tmpfs /tmp:rw,noexec,nosuid,size=64m"
OPTS="$OPTS --cap-drop ALL --security-opt no-new-privileges"
OPTS="$OPTS --pids-limit 256 --memory 1g --memory-swap 1g"
OPTS="$OPTS --user $(id -u):$(id -g) --workdir /repo"
OPTS="$OPTS -e HOME=/tmp -e HARNESS_ROOT=/repo"
OPTS="$OPTS -v $REPO_ROOT:/repo:ro -v $CACHE_DIR:/toolchain:ro"
if [ "$IMAGE_KIND" = node ]; then
  OPTS="$OPTS -e HARNESS_TYPESCRIPT=/toolchain/node_modules/typescript"
fi

# Keep stdin attached when it is a pipe (JSON request in), never when it is a terminal.
case "$-" in
  *i*) : ;;
  *) OPTS="$OPTS -i" ;;
esac

# shellcheck disable=SC2086  # deliberate word splitting of $OPTS, see the guard above
exec docker run $OPTS "$IMAGE" "$@"
