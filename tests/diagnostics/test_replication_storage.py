"""Opt-in PostgreSQL check: python3 -B tests/diagnostics/test_replication_storage.py.

Uses only a preloaded PostgreSQL 17 image and synthetic data on tmpfs. No host
ports, host mounts, credentials, network or external database connection.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "tools/diagnostics/replication_storage.sql"
POLICY = {"detail": "on", "retention_days": "30", "restore_days": "25", "offline_days": "15"}

# Minimal projections of migrations 0019-0022. All dates are relative to the
# container clock. The 35-day row is inside the combined 40-day recovery horizon.
FIXTURE = """
CREATE TABLE replication_inbox (
    tenant_id uuid DEFAULT '10000000-0000-0000-0000-000000000001',
    origin_installation_id uuid DEFAULT '20000000-0000-0000-0000-000000000001',
    stream_kind text DEFAULT 'signal_operational', stream_generation uuid DEFAULT '30000000-0000-0000-0000-000000000001',
    source_epoch bigint DEFAULT 1, seq bigint, state text DEFAULT 'APPLIED',
    received_at timestamptz DEFAULT now() - interval '100 days', applied_at timestamptz DEFAULT now() - interval '90 days',
    lease_owner text, lease_until timestamptz, retry_after timestamptz, content_hash text DEFAULT 'example',
    reason_code text, td_applied boolean DEFAULT true, payload_json jsonb DEFAULT '{"example":"fixture-only"}');
CREATE TABLE replication_outbox (
    tenant_id uuid DEFAULT '10000000-0000-0000-0000-000000000001',
    peer_trust_id uuid DEFAULT '40000000-0000-0000-0000-000000000001',
    stream_kind text DEFAULT 'signal_operational', stream_generation uuid DEFAULT '30000000-0000-0000-0000-000000000001',
    source_epoch bigint DEFAULT 1, seq bigint, state text DEFAULT 'ACKED', lease_token uuid,
    created_at timestamptz DEFAULT now() - interval '100 days', applied_at timestamptz DEFAULT now() - interval '90 days',
    receipt_at timestamptz DEFAULT now() - interval '92 days', lease_until timestamptz, superseded_by_seq bigint,
    content_hash text DEFAULT 'example', error_code text, payload_json jsonb DEFAULT '{"example":"fixture-only"}');
CREATE TABLE replication_checkpoints (tenant_id uuid, peer_installation_id uuid, stream_kind text,
    stream_generation uuid, contiguous_received bigint, contiguous_applied bigint);
CREATE TABLE replication_applied_coverage (tenant_id uuid, peer_trust_id uuid, source_epoch bigint,
    stream_kind text, stream_generation uuid, acked_ranges int8multirange);
CREATE TABLE replication_gap_ranges (tenant_id uuid, resolution text);
CREATE TABLE replication_capture_intents (tenant_id uuid, state text);
CREATE TABLE replication_epoch_transitions (tenant_id uuid, state text);
CREATE TABLE replication_backfill_jobs (tenant_id uuid, status text);
INSERT INTO replication_inbox(seq) VALUES (1), (1001);
INSERT INTO replication_inbox(seq, state) VALUES (2,'RECEIVED'),(3,'WAITING_METADATA'), (4,'APPLYING'),
    (5,'FENCED'), (6,'POLICY_EXCLUDED'), (7,'QUARANTINED');
INSERT INTO replication_inbox(seq, applied_at) VALUES (8, now() - interval '35 days'), (9,NULL);
INSERT INTO replication_inbox(seq, stream_kind) VALUES (10,'model_recorded');
INSERT INTO replication_inbox(seq, td_applied) VALUES (11,false);
INSERT INTO replication_inbox(seq, retry_after) VALUES (12,now());
INSERT INTO replication_inbox(seq, reason_code) VALUES (13,'CHECK');
INSERT INTO replication_inbox(seq, lease_owner) VALUES (14,'worker');
INSERT INTO replication_inbox(seq, payload_json) VALUES (15,'{"_factorix_archive_v1":"sample"}');
INSERT INTO replication_outbox(seq) VALUES (1), (1002);
INSERT INTO replication_outbox(seq, source_epoch) VALUES (2,2);
INSERT INTO replication_outbox(seq, state) VALUES (3,'PREPARED'), (4,'READY'), (5,'IN_FLIGHT'),(6,'RECEIPTED'),
    (7,'REPAIR'), (8,'QUARANTINED'), (9,'FENCED'), (10,'GAP');
INSERT INTO replication_outbox(seq, receipt_at) VALUES (11,NULL);
INSERT INTO replication_outbox(seq, superseded_by_seq) VALUES (12,13);
INSERT INTO replication_outbox(seq, lease_until) VALUES (13,now());
INSERT INTO replication_checkpoints SELECT tenant_id, origin_installation_id, stream_kind, stream_generation, 2000, 1000
    FROM replication_inbox WHERE seq = 1;
INSERT INTO replication_applied_coverage SELECT tenant_id, peer_trust_id, source_epoch, stream_kind,
    stream_generation, '{[1,1001]}'::int8multirange FROM replication_outbox WHERE seq = 1;
INSERT INTO replication_gap_ranges VALUES ('10000000-0000-0000-0000-000000000002','UNRESOLVED');
"""


def docker(*args, sql=None):
    return subprocess.run(["docker", *args], input=sql, check=True, stdout=subprocess.PIPE,
                          text=True, timeout=60).stdout.strip()


@unittest.skipUnless(__name__ == "__main__" or os.getenv("FACTORIX_TEST_STORAGE_DIAGNOSTIC") == "1",
                     "Run explicitly with a local postgres:17-alpine image.")
class StorageDiagnostic(unittest.TestCase):
    def test_local_postgres(self):
        image = docker("image", "inspect", "postgres:17-alpine", "--format", "{{.Id}}")
        self.assertTrue(image.startswith("sha256:"))
        cid = docker("run", "-d", "--pull=never", "--network", "none", "--read-only",
                     "--tmpfs", "/var/lib/postgresql/data:rw,size=192m", "--tmpfs", "/var/run/postgresql",
                     "--tmpfs", "/tmp", "--memory=384m", "-e", "POSTGRES_PASSWORD=fixture-only",
                     image, "-c", "listen_addresses=")

        def query(sql, **params):
            opts = [flag for key, val in params.items() for flag in ("-v", f"{key}={val}")]
            return docker("exec", "-i", cid, "psql", "-XqAt", "-U", "postgres", "-v", "ON_ERROR_STOP=1",
                          *opts, sql=sql)

        def report(**params):
            rows = query(REPORT.read_text(encoding="utf-8"), **params)
            self.assertNotIn("fixture-only", rows)
            lines = [line.split("|") for line in rows.splitlines()]
            self.assertEqual(lines[0][0], "snapshot")
            self.assertEqual(lines[0][2], "on")
            self.assertIn("replication_inbox", [row[1] for row in lines if row[0] == "relation"])
            details = [row for row in lines if row[0] == "dry_run"]
            self.assertTrue(all(row[-1] == "f" for row in details))
            return details

        try:
            for _ in range(100):
                if docker("exec", cid, "sh", "-c", "cat /proc/1/comm") == "postgres":
                    try:
                        if query("SELECT 1") == "1":
                            break
                    except subprocess.CalledProcessError:
                        pass
                time.sleep(.15)
            else:
                self.fail("isolated postgres did not start")
            query(FIXTURE)
            self.assertFalse(report())
            for policy in ({"detail": "on"}, {**POLICY, "offline_days": "0"}):
                rows = report(**policy)
                self.assertTrue(any(r[8] == "WINDOWS_UNCONFIRMED" for r in rows))
                self.assertEqual(sum(int(r[-3]) for r in rows), 0)
            rows = report(**POLICY)
            self.assertEqual(sum(int(row[11]) for row in rows), 30)
            self.assertEqual(sorted(row[1] for row in rows if int(row[-3])), ["inbox", "outbox"])
            self.assertEqual(sum(int(row[-3]) for row in rows), 2)
            self.assertTrue(all(int(row[-2]) > 0 for row in rows if int(row[-3])))
            self.assertTrue(all(int(row[-4]) > 0 for row in rows if row[7] in ("READY", "RECEIVED")))
            self.assertTrue({"NO_ACK_COVERAGE", "NO_CONTIGUOUS_PROOF", "SUPERSEDED", "LEASE_OR_RETRY",
                             "NO_RECEIPT", "INSIDE_REPLAY_WINDOW", "FIELD_PATH_REQUIRED", "PROOF_INCOMPLETE",
                             "INVALID_APPLIED_AT", "NO_TD_CONFIRMATION", "ALREADY_ARCHIVED"} <= {row[8] for row in rows})
            self.assertTrue(all(int(r[-3]) == 0 for r in rows if r[7] not in ("ACKED", "APPLIED")))
            query("""
                INSERT INTO replication_gap_ranges SELECT tenant_id, 'UNRESOLVED' FROM replication_inbox WHERE seq = 1;
                INSERT INTO replication_epoch_transitions SELECT tenant_id, 'PENDING' FROM replication_inbox WHERE seq = 1;
                INSERT INTO replication_capture_intents SELECT tenant_id, 'PENDING' FROM replication_inbox WHERE seq = 1;
                INSERT INTO replication_backfill_jobs SELECT tenant_id, 'RUNNING' FROM replication_inbox WHERE seq = 1;
            """)
            rows = report(**POLICY)
            self.assertEqual(sum(int(r[-3]) for r in rows), 0)
            self.assertTrue(all(r[9] == "BACKFILL+EPOCH_PENDING+INTENT_PENDING+OPEN_GAP" for r in rows))
            self.assertEqual(query("SELECT count(*) FROM replication_inbox"), "16")
            self.assertEqual(query("SELECT count(*) FROM replication_outbox"), "14")
        finally:
            docker("rm", "-f", "-v", cid)
            self.assertFalse(docker("ps", "-aq", "--filter", "id=" + cid))
            print("Isolated tmpfs fixture removed and absence verified.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
