"""Opt-in real RabbitMQ stop-admission drill using the pinned local broker only (G3 component proof).

Run on an isolated Docker host with the pinned images and the AMQP client cache
under ~/.cache/factorix/recovery-deps or FACTORIX_RMQ_RECOVERY_DEPS:
  FACTORIX_RMQ_STOP_DRILL=1 python3 -B -m unittest discover \
      -s tests/recovery -p test_rmq_stop_admission_drill.py -v
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import test_rmq_cold_backup_drill as cold  # noqa: E402

EXPECTED_ALIAS = "factorix-deps/rabbitmq:4.4.0-management-alpine-5a0b568e"
EXPECTED_INDEX = "sha256:5a0b568efe25b2f0f3bf22a63151aa78a74daea6bf821432010f776bc3050978"
EXPECTED_MANIFEST = "sha256:598b474e2511f37a7408f3fa580f002684638f4ad6401395102b51e3209a9a51"
EXPECTED_SOURCE = "rabbitmq:4.4.0-management-alpine"
PYTHON_IMAGE_ID = "sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64"
DRILL_ENV = "FACTORIX_RMQ_STOP_DRILL"
PROBE = "tests/recovery/rmq_stop_admission_probe.py"


def _expected_body(seq: int, run_id: str) -> bytes:
    return json.dumps({"run_id": run_id, "seq": seq, "synthetic": True}, sort_keys=True, separators=(",", ":")).encode()


class RabbitMqStopAdmissionDrillTest(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get(DRILL_ENV) == "1",
        "set FACTORIX_RMQ_STOP_DRILL=1 on the isolated host runner",
    )
    def test_late_delivery_during_real_consumer_stop_is_requeued_then_readable(self) -> None:
        if os.environ.get("FACTORIX_RECOVERY_DOCKER"):
            self.fail("caller Docker CLI override is not permitted for this drill")
        cold._local_engine_id()
        lock = json.loads((ROOT / "infrastructure" / "distribution" / "image-lock.json").read_text(encoding="utf-8"))
        locked = lock["images"]["rabbitmq"]
        if (
            locked.get("source") != EXPECTED_SOURCE
            or locked.get("alias") != EXPECTED_ALIAS
            or locked.get("image_id") != EXPECTED_INDEX
            or locked.get("manifest_digest") != EXPECTED_MANIFEST
        ):
            self.fail("RabbitMQ image-lock pin differs from expected verified official identity")
        observed = cold._ok(
            ["image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", EXPECTED_ALIAS], timeout=30
        ).decode("ascii", "strict").strip().split()
        if observed != [EXPECTED_MANIFEST, "linux/amd64"]:
            self.fail("cached broker alias does not match pinned linux/amd64 platform manifest")
        py_observed = cold._ok(
            ["image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", PYTHON_IMAGE_ID], timeout=30
        ).decode("ascii", "strict").strip().split()
        if py_observed != [PYTHON_IMAGE_ID, "linux/amd64"]:
            self.fail("cached Python client image does not match pinned ID/platform")
        deps = cold.recovery_deps()
        if not (deps / "aio_pika").is_dir() or not (ROOT / PROBE).is_file():
            self.fail("offline client dependency cache or probe source is unavailable")

        tag = secrets.token_hex(4)
        run_id = "fxrecrmqstop" + secrets.token_hex(4)
        broker = f"fxrec-test-rmq-stop-{tag}"
        network = f"fxrec-test-net-rmq-stop-{tag}"
        volume = f"fxrec-test-vol-rmq-stop-{tag}"
        node_host = f"fxrec-rmq-stop-{tag}"
        node_name = f"rabbit@{node_host}"
        client = f"fxrec-test-rmq-client-{tag}"
        user = "fxrec_" + secrets.token_hex(4)
        password = secrets.token_urlsafe(24)
        for kind, name in (("container", broker), ("container", client), ("network", network), ("volume", volume)):
            cold._assert_absent(kind, name)

        created_volumes: list[str] = []
        created_networks: list[str] = []
        receipt = None
        with tempfile.TemporaryDirectory(prefix="fxrec-rmq-stop-") as work_s:
            work = Path(work_s)
            os.chmod(work, stat.S_IRWXU)
            try:
                created_networks.append(network)
                cold._ok([
                    "network", "create", "--internal",
                    "--label", f"{cold.TEST_LABEL}=true", "--label", f"{cold.RUN_LABEL}={run_id}",
                    network,
                ], timeout=30)
                cold._verify_network(network, run_id)
                created_volumes.append(volume)
                cold._ok([
                    "volume", "create",
                    "--label", f"{cold.TEST_LABEL}=true", "--label", f"{cold.RUN_LABEL}={run_id}",
                    volume,
                ], timeout=30)
                cold._require_owned_labels(cold._inspect_labels("volume", volume), run_id)
                cold._start_broker(
                    name=broker, network=network, volume=volume,
                    node_host=node_host, node_name=node_name, user=user, password=password,
                    run_id=run_id, image_id=EXPECTED_MANIFEST, work=work,
                )
                envfile = work / f"client-{secrets.token_hex(4)}.env"
                cold._write_private_env(envfile, {
                    "FX_BROKER_HOST": broker,
                    "FX_BROKER_USER": user,
                    "FX_BROKER_PASSWORD": password,
                    "FX_RUN_ID": run_id,
                    "PYTHONDONTWRITEBYTECODE": "1",
                })
                cmd = [
                    "run", "--rm", "--pull", "never", "--network", network,
                    "--name", client,
                    "--label", f"{cold.TEST_LABEL}=true", "--label", f"{cold.RUN_LABEL}={run_id}",
                    "--read-only", "--user", "1000:1000", "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges:true",
                    "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
                    "--env-file", str(envfile),
                    "-e", "PYTHONPATH=/repo:/repo/apps/center/src:/repo/apps/shared/src:/deps",
                    "-v", f"{ROOT}:/repo:ro", "-v", f"{deps}:/deps:ro",
                    "--entrypoint", "python3", PYTHON_IMAGE_ID,
                    "-B", f"/repo/{PROBE}",
                ]
                cp = cold._run(cmd, timeout=180.0)
                if cp.returncode != 0:
                    safe = [
                        line for line in cp.stderr.decode("utf-8", "replace").splitlines()
                        if line.startswith("PROBE_FAIL")
                    ]
                    self.fail(
                        f"stop-admission probe failed rc={cp.returncode} "
                        f"detail={' | '.join(safe)[:300]}"
                    )
                try:
                    lines = [line for line in cp.stdout.decode("utf-8", "strict").splitlines() if line.strip()]
                    receipt = json.loads(lines[-1])
                except (ValueError, UnicodeError, IndexError):
                    self.fail("stop-admission probe output was not a valid receipt")
            finally:
                cleanup_error = None
                try:
                    cold._cleanup_run(run_id, created_volumes, created_networks)
                except Exception as exc:  # noqa: BLE001
                    cleanup_error = type(exc).__name__
                if cleanup_error is not None:
                    self.fail(f"task-owned RabbitMQ fixture cleanup failed: {cleanup_error}")

        if receipt is None:
            self.fail("stop-admission drill returned no receipt")
        first_id, second_id = f"mid-{run_id}-a", f"mid-{run_id}-b"
        first_hash = hashlib.sha256(_expected_body(1, run_id)).hexdigest()
        second_hash = hashlib.sha256(_expected_body(2, run_id)).hexdigest()
        self.assertEqual(receipt.get("status"), "RMQ_STOP_ADMISSION_DRILL_PASS")
        self.assertEqual(receipt.get("run_id"), run_id)
        self.assertEqual(receipt.get("published_message_ids"), [first_id, second_id])
        self.assertEqual(receipt.get("published_body_sha256"), [first_hash, second_hash])
        self.assertEqual(receipt.get("confirmed_publishes"), 2)
        self.assertEqual(receipt.get("handler_called_ids"), [first_id])
        self.assertEqual(receipt.get("consumer_metrics"), {"acked": 1, "retry": 0, "dlq": 0})
        self.assertEqual(receipt.get("persisted"), {
            "message_id": second_id, "body_sha256": second_hash, "redelivered": True, "delivery_mode": 2,
        })
        self.assertEqual(receipt.get("ready_counts_after_stop"), {"legacy": 1, "live": 0, "dlq": 0})
        self.assertEqual(receipt.get("ready_counts_after_ack"), {"legacy": 0, "live": 0, "dlq": 0})
        self.assertEqual(receipt.get("inflight_tasks_after_stop"), 0)
        receipt.update({
            "broker_image_alias": EXPECTED_ALIAS,
            "broker_image_manifest": EXPECTED_MANIFEST,
            "broker_image_index": EXPECTED_INDEX,
            "python_client_image": PYTHON_IMAGE_ID,
            "cleanup": {"containers": 0, "networks": 0, "volumes": 0},
        })
        print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
