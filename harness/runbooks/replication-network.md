# Reproduce Edge–Center network trials

Use this runbook for M01–M11 evidence on Linux. The [runner](../ops/replication-network.sh) creates a private Docker network and PostgreSQL 17 on tmpfs. Two Edge sender processes and one Center process share the test runner’s network namespace and use distinct databases. A userspace relay carries TLS ciphertext. The receiver enforces its normal WSS listener and peer authentication.

## Prepare the test images

Use Bash, Git, Python 3 and Docker on the test host. Reserve 0.95 CPU and 1,400 MiB of container memory. Each invocation runs one suite. Use a locally prepared Python 3.12 test image with Bash, tar, pytest, pytest-asyncio and the [runtime](../../infrastructure/docker/requirements.txt) and [rendering dependencies](../../infrastructure/docker/requirements-render.txt). To prepare that image once, run these commands from the checkout root on a host with package access.

```bash
docker pull postgres:17-alpine
docker build -t factorix-network-tests:local -f - infrastructure/docker <<'DOCKERFILE'
FROM python:3.12-slim-bookworm
COPY requirements.txt requirements-render.txt /tmp/
RUN python -m pip install --no-cache-dir -r /tmp/requirements.txt && \
    python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r /tmp/requirements-render.txt && \
    python -m pip install --no-cache-dir pytest pytest-asyncio
DOCKERFILE
```

To use an existing equivalent image, set `FACTORIX_TEST_IMAGE` to its local tag. The runner uses local images, generates per-run test credentials, mounts test inputs read-only and publishes no ports.

## Choose a suite

| Command, from the checkout root | Evidence |
|---|---|
| `bash harness/ops/replication-network.sh support` | Guarded PG and unit checks for invite expiry/reuse, TLS pinning, clock bounds, epoch fences, mapping conflicts, replay and rotation. |
| `bash harness/ops/replication-network.sh profiles` | `M_NETWORK` records per-origin p95/p99 at 0/50/100/200 ms added RTT, 1%/3% probabilistic TCP loss, 5/1 Mbps caps, a 30-second outage and five 15-second outages with 30-second recovery windows. Allow about eight minutes. |
| `bash harness/ops/replication-network.sh history` | `M_HISTORY` records generated JSON bytes, TLS bytes, Live progress and time to durable PostgreSQL history receipt under a shared bandwidth cap. TDengine materialization requires a separate trial. |
| `bash harness/ops/replication-network.sh mixed` | `M_MIXED` and `M_OUTBOUND` cover a lost snapshot ACK, rolling sender replacement, credential rotation, restart and a refused reverse probe. Requires the local `v1.0.0` tag at the SHA pinned in the test. The old Python sender uses the test image dependencies and current schema. |
| `bash harness/ops/replication-network.sh long-outage` | Two simultaneous Edge link outages of 600 and 3,600 seconds. Each Edge commits a new sequence every minute. Allow at least 72 minutes including migration and reconnect. |

Record the runner’s Git revision, image IDs, test file hashes, metrics, pytest summary and shell exit status. Keep the full output outside Git. A p99 from 20 observations per origin is the largest observation in that sample. The loss figure configures packet-drop probability. Kernel retransmissions also include other TCP traffic in the runner namespace.

The exit trap removes the containers labelled for that invocation and its private network. If the host terminates unexpectedly, identify survivors by the `factorix.network-test` label and its run ID before cleanup. Run three-host LAN/DNS, one-sided outages, Alarm/KPI and appliance OTA acceptance separately. See [distributed Edge and Center acceptance](edge-center-acceptance.md) and the [operator guide](../../wiki/kiem-tra-lien-ket-edge-center.md).
