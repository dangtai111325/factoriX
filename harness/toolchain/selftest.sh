#!/bin/sh
# harness/toolchain/selftest.sh — prove the sandbox and the extractor behave as documented.
#
# Checks, in order: pinned runtimes, offline compiler access, network isolation, absence of host
# credentials and host mounts, then the extractor's behavioural suite (harness/toolchain/selftest.mjs)
# and a full-repository run whose output must be stable across two invocations.
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$HERE/pins.env"

echo "== pinned runtimes"
"$HERE/run.sh" node --version
"$HERE/run.sh" --image python -- python3 -c 'import sys; print(sys.version.split()[0])'

echo "== typescript reachable offline"
"$HERE/run.sh" node -e 'const ts = require(process.env.HARNESS_TYPESCRIPT); console.log("typescript " + ts.version);'

echo "== network must be unreachable"
"$HERE/run.sh" node -e '
const net = require("net");
const socket = net.connect({ host: "1.1.1.1", port: 80 });
let settled = false;
const finish = (message, code) => { if (settled) return; settled = true; console.log(message); process.exit(code); };
socket.on("connect", () => finish("UNEXPECTED-CONNECT: network is reachable", 1));
socket.on("error", () => finish("offline-ok: connection refused", 0));
setTimeout(() => finish("offline-ok: connection timed out", 0), 4000);
'

echo "== no host environment or host paths inside the sandbox"
"$HERE/run.sh" node -e '
const fs = require("fs");
const leaked = Object.keys(process.env).filter((key) =>
  /(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AWS_|GCP_|AZURE_|SSH_|GITHUB_|NPM_)/i.test(key));
if (leaked.length > 0) { console.error("FAIL: environment leaked: " + leaked.join(",")); process.exit(1); }
for (const path of ["/var/run/docker.sock", "/srv/dangtai", "/home/dangtai", "/opt/factorix"]) {
  if (fs.existsSync(path)) { console.error("FAIL: host path visible: " + path); process.exit(1); }
}
console.log("sandbox-ok: env=" + Object.keys(process.env).sort().join(","));
'

echo "== extractor behaviour suite"
"$HERE/run.sh" node /repo/harness/toolchain/selftest.mjs

echo "== full repository extraction is stable and non-empty"
tmp_a=$(mktemp)
tmp_b=$(mktemp)
trap 'rm -f "$tmp_a" "$tmp_b"' EXIT

"$HERE/extract.sh" apps/web/src > "$tmp_a"
"$HERE/extract.sh" apps/web/src > "$tmp_b"

if [ ! -s "$tmp_a" ]; then
  echo "FAIL: extraction produced no output" >&2
  exit 1
fi
if ! grep -q '"files"' "$tmp_a"; then
  echo "FAIL: output does not match the extractor contract" >&2
  exit 1
fi

files=$(grep -o '"symbols":' "$tmp_a" | wc -l | tr -d ' ')
first=$(sha256sum < "$tmp_a" | cut -d' ' -f1)
second=$(sha256sum < "$tmp_b" | cut -d' ' -f1)
if [ "$first" != "$second" ]; then
  echo "FAIL: extraction is not deterministic ($first vs $second)" >&2
  exit 1
fi
echo "deterministic-ok: files=$files bytes=$(wc -c < "$tmp_a" | tr -d ' ') sha256=$first"

echo "selftest: OK"
