"""Opt-in, isolated coordinated cold drill with two recovery points and fresh targets.

No live stack arguments. Only locally cached dependencies, fresh private networks,
synthetic credentials, explicit restore allow markers and narrowly scoped cleanup.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time
from tempfile import TemporaryDirectory

import pytest

import test_rmq_cold_backup_drill as rmq
import test_tdengine_encrypted_restore_drill as td
from test_docker_integration import pg_stack  # noqa: F401 - fixture with synthetic-only guards

from tools.recovery.adapters import ConfigIdentityAdapter, PostgresAdapter, SpoolAdapter, TdengineLogicalDumpAdapter
from tools.recovery.archive import ArchiveWriter, verify_archive
from tools.recovery.barrier import BarrierParticipant, MaintenanceBarrier
from tools.recovery.coordination import Inventory, capture_drill, reconcile_events
from tools.recovery.docker_ops import pg_target_identity, psql_query, write_allow_marker
from tools.recovery.errors import MaintenanceActive, ManifestError
from tools.recovery.keys import generate_key_file, load_key_source
from tools.recovery.manifest import require_complete_archive


class History:
    def __init__(self, work):
        self.tag = secrets.token_hex(4)
        self.db = "fxrec_src_" + self.tag
        self.net = "fxrec-test-td-net-" + self.tag
        self.work = work
        self.created = {"container": [], "network": [], "volume": []}
        self.helper = td.TdengineEncryptedRestoreDrill()
        self.source = None

    def create(self, kind, name):
        assert td._inspect(kind, name) is None
        entry = self.helper._new_entry(self.created, kind, name)
        td._docker([kind, "create", *(["--internal"] if kind == "network" else []),
                    "--label", td.TEST_LABEL + "=true", "--label", td.RUN_LABEL + "=" + self.tag, name])
        self.helper._bind_created_id(kind, entry, self.tag)
        return name

    def engine(self, role):
        prefix = f"fxrec-test-td-{role}-{self.tag}"
        assert td._inspect("container", prefix) is None
        data, logs = (self.create("volume", prefix + suffix) for suffix in ("-data", "-log"))
        password = td._pwd()
        cid = self.helper._launch(prefix, self.net, data, logs, prefix + ".test", password,
                                  self.tag, self.work, self.created)
        td._ready(cid, password)
        info = td._fresh_owned_container(cid, prefix, self.tag)
        assert td._mount_map(info) == {"/var/lib/taos": data, "/var/log/taos": logs}
        return cid, password, prefix

    def start(self):
        self.helper._verify_image_lock()
        self.helper._host_image_id()
        self.create("network", self.net)
        self.source = self.engine("src")
        cid, password, _ = self.source
        self.now = int(time.time() * 1000) - 20000
        td._seed(cid, self.db, password, self.now)

    def snapshot(self):
        return td._snapshot(self.source[0], self.db, self.source[1])

    def backup(self, writer, folder):
        cid, password, _ = self.source
        remote = "/tmp/dump-" + folder.name
        td._docker(["exec", cid, "mkdir", "-m", "700", remote])
        result = td._pty_tool(cid, ["-D", self.db, "-o", remote], password)
        assert "SUCCESS (BACKUP)" in result and "failed=0" in result
        staged = td._stage(folder, self.db, td._capture(cid, remote, self.db))
        return TdengineLogicalDumpAdapter(staged, self.db).backup(writer)

    def restore(self, verified, generation):
        cid, password, name = self.engine("dst" + str(generation))
        src, _, src_name = self.source
        info = td._fresh_owned_container(cid, name, self.tag)
        td._assert_restore_target_guard(
            source_id=src, target_info=info, target_id=cid, run_id=self.tag,
            source_mounts=td._mount_map(td._fresh_owned_container(src, src_name, self.tag)),
            target_mounts=td._mount_map(info), target_password=password, fixture_database=self.db,
        )
        prefix = "tdengine/" + self.db + "/"
        paths = verified.manifest["components"]["tdengine"]["files"]
        assert paths and all(path.startswith(prefix) for path in paths)
        files = {p[len(prefix):]: b"".join(verified.iter_file(p)) for p in paths}
        payload = td._tar_bytes(files, self.db)
        assert len(payload) <= td.MAX_TRANSPORT
        remote = "/tmp/restore-" + self.tag
        td._docker(["exec", cid, "mkdir", "-m", "700", remote])
        td._docker(["exec", "-i", cid, "tar", "--no-same-owner", "-xf", "-", "-C", remote], data=payload)
        td._check_restore_stage_private(cid, [remote, remote + "/" + self.db])
        result = td._pty_tool(cid, ["-i", remote], password, timeout=120)
        assert "SUCCESS (RESTORE)" in result and "failed=0" in result
        return td._snapshot(cid, self.db, password)


class Broker:
    def __init__(self, work):
        self.work = work
        self.tag = secrets.token_hex(4)
        self.run = "fxrecrmq" + self.tag
        self.volumes, self.networks = [], []
        self.source = "fxrec-test-rmq-src-" + self.tag
        self.host = "fxrec-rmq-" + self.tag
        self.node = "rabbit@" + self.host
        self.queues = ("q-quorum-" + self.tag, "q-classic-" + self.tag)
        self.user, self.password = "fxrec_" + self.tag, secrets.token_urlsafe(24)
        self.labels = {rmq.TEST_LABEL: "true", rmq.RUN_LABEL: self.run}
        self.deps = rmq.recovery_deps()
        lock = json.loads((rmq.ROOT / "infrastructure/distribution/image-lock.json").read_text())
        pin = lock["images"]["rabbitmq"]
        self.image = rmq._ok(["image", "inspect", "--format", "{{.Id}}", pin["alias"]]).decode().strip()
        assert self.image in {pin["manifest_digest"], pin["image_id"]}
        self.python = rmq._ok(["image", "inspect", "--format", "{{.Id}}", rmq.PYTHON_CLIENT_IMAGE]).decode().strip()
        self.uid, self.gid = rmq._rabbitmq_identity(self.image)

    def resources(self, role):
        for kind, collection in (("network", self.networks), ("volume", self.volumes)):
            name = f"fxrec-test-{'net' if kind == 'network' else 'vol'}-rmq-{role}-{self.tag}"
            rmq._assert_absent(kind, name)
            rmq._ok([kind, "create", *(["--internal"] if kind == "network" else []),
                     "--label", rmq.TEST_LABEL + "=true", "--label", rmq.RUN_LABEL + "=" + self.run, name])
            collection.append(name)
            rmq._require_owned_labels(rmq._inspect_labels(kind, name), self.run)
        rmq._verify_network(self.networks[-1], self.run)
        return self.networks[-1], self.volumes[-1]

    def launch(self, name, net, volume, mode):
        rmq._assert_absent("container", name)
        rmq._start_broker(name=name, network=net, volume=volume, node_host=self.host,
                          node_name=self.node, user=self.user, password=self.password,
                          run_id=self.run, image_id=self.image, work=self.work)
        return rmq._amqp_client(network=net, host=name, mode=mode, tag=self.tag, queue0=self.queues[0],
                                queue1=self.queues[1], user=self.user, password=self.password,
                                expected_count=3, deps=self.deps, work=self.work, run_id=self.run,
                                python_image_id=self.python)

    def start(self):
        net, self.volume = self.resources("src")
        result = self.launch(self.source, net, self.volume, "populate")
        assert result["confirmed"] == 6
        self.source_id = rmq._inspect_container(self.source)["Id"]

    def stop(self):
        rmq._ok(["stop", "--time", "30", self.source_id], timeout=60)
        self.stopped()

    def stopped(self):
        state = rmq._inspect_container(self.source)
        assert state["Id"] == self.source_id and not state["State"]["Running"]
        assert state["State"]["ExitCode"] == 0 and state["RestartCount"] == 0

    def backup(self, writer):
        self.stopped()
        validator = rmq.TarTreeValidator(expected_uid=self.uid, expected_gid=self.gid, expected_node_name=self.node)
        writer.add_file_stream(rmq.RMQ_TAR_PATH, rmq._capture_chunks(
            volume=self.volume, image_id=self.image, uid=self.uid, gid=self.gid,
            validator=validator, run_id=self.run,
        ), component="rmq")
        return {"files": [rmq.RMQ_TAR_PATH], "status": "BACKED_UP",
                "details": {"members": validator.members, "node": self.node}}, {"redacted": True}

    def restore(self, verified, generation):
        self.stopped()
        role = "dst" + str(generation)
        net, volume = self.resources(role)
        empty, _ = rmq._probe_empty_target_volume(
            volume=volume, image_id=self.image, uid=self.uid, gid=self.gid, run_id=self.run,
        )
        attachments = rmq._ok(["ps", "-aq", "--no-trunc", "--filter", "volume=" + volume]).decode().split()
        rmq.validate_rmq_restore_target_guard(
            source_name=self.source, source_info=rmq._inspect_container(self.source),
            source_volume=self.volume, source_volume_labels=rmq._inspect_labels("volume", self.volume),
            target_volume=volume, target_volume_labels=rmq._inspect_labels("volume", volume),
            target_labels=self.labels, image_id=self.image, node_name=self.node, run_id=self.run,
            target_empty=empty, target_running=False, target_node_name=self.node,
            target_image_id=self.image, target_attachments=attachments,
        )
        validator = rmq.TarTreeValidator(expected_uid=self.uid, expected_gid=self.gid, expected_node_name=self.node)
        for chunk in verified.iter_file(rmq.RMQ_TAR_PATH):
            validator.feed(chunk)
        validator.finish()
        rmq._restore_tar_stream(volume=volume, image_id=self.image, uid=self.uid, gid=self.gid,
                                chunks=verified.iter_file(rmq.RMQ_TAR_PATH), run_id=self.run)
        result = self.launch("fxrec-test-rmq-" + role + "-" + self.tag, net, volume, "verify")
        return [(row["event_uid"], row["body_sha256"]) for key in self.queues for row in result[key]]


def _rows(snapshot):
    return [(row[3], hashlib.sha256(json.dumps(row, separators=(",", ":")).encode()).hexdigest())
            for row in snapshot["rows"]]


def _pg_rows(endpoint, table):
    sql = f"SELECT uid, value FROM app.{table} ORDER BY uid"
    return dict(line.split("|", 1) for line in psql_query(endpoint, sql).splitlines() if line)


def _set_pg(endpoint, table, rows):
    # Only fixture-generated identifiers, hex digests and constant dispositions.
    values = ",".join(f"('{uid}','{value}')" for uid, value in rows.items())
    psql_query(endpoint, f"TRUNCATE app.{table}; INSERT INTO app.{table} VALUES {values}")


def _run_generations(pg, work, history, broker):
    key_path = work / "key.hex"
    generate_key_file(key_path)
    key = load_key_source(key_file=key_path)
    config = work / "config"
    config.mkdir(mode=0o700)
    identity = config / "identity.bin"
    identity.write_bytes(secrets.token_bytes(32))
    identity.chmod(0o600)
    spool = work / "spool.sqlite"
    source = pg["source"]
    for table in ("cutoff_events", "delivery_cutoff", "alarm_cutoff"):
        psql_query(source, f"CREATE TABLE app.{table}(uid text PRIMARY KEY, value text NOT NULL)")
    queue = [(uid, hashlib.sha256(body).hexdigest())
             for qi in range(2) for i in range(3) for _, body, uid in [rmq._fixture_message(broker.tag, qi, i)]]
    barrier = MaintenanceBarrier(work / "barrier")
    names = ("acquisition", "ingestion", "scheduler", "replication", "output")
    people = [BarrierParticipant(barrier, name, ttl_seconds=300) for name in names]
    for person in people:
        person.register()
    snapshots = {}
    for gen in (1, 2):
        folder = work / f"generation{gen}"
        folder.mkdir(mode=0o700)
        if gen == 2:
            td._sql(history.source[0], f"INSERT INTO {history.db}.d1 VALUES "
                    f"({history.now + 6000}, 91.25, 1, 'ev-0004')", history.source[1])
        snap = history.snapshot()
        recorded = _rows(snap)
        assert len(recorded) == 4 + gen
        pending = [queue[0]] + [(f"s-{i}", hashlib.sha256(str(i).encode()).hexdigest()) for i in range(gen)]
        with sqlite3.connect(spool) as db:
            db.execute("CREATE TABLE IF NOT EXISTS pending(uid TEXT PRIMARY KEY, digest TEXT NOT NULL)")
            db.execute("DELETE FROM pending")
            db.executemany("INSERT INTO pending VALUES (?,?)", pending)
        db.close()
        spool.chmod(0o600)
        ledger = dict([*recorded, *queue, *pending])
        output = {recorded[0][0]: "SENT", queue[1][0]: "SENDING"}
        alarm = {"process": "OPEN" if gen == 1 else "ACKNOWLEDGED"}
        for name, data in (("cutoff_events", ledger), ("delivery_cutoff", output), ("alarm_cutoff", alarm)):
            _set_pg(source, name, data)
        lease = barrier.acquire(holder="drill", ttl_seconds=300, required_participants=names)
        try:
            for person in people:
                with pytest.raises(MaintenanceActive):
                    person.check_write()
                person.ack_pause(lease)
            if gen == 1:
                broker.stop()
            archive = folder / "all.fxr"
            started = time.monotonic()
            with ArchiveWriter(archive, key_source=key, chunk_size=65536) as writer:
                manifest = capture_drill(writer, barrier, lease, readers={
                    "postgres": PostgresAdapter(source, run_id=pg["run_id"]).backup,
                    "tdengine": lambda w: history.backup(w, folder),
                    "rmq": broker.backup,
                    "spool": SpoolAdapter(spool).backup,
                    "config_identity": ConfigIdentityAdapter(config).backup,
                }, assert_quiescent=broker.stopped)
            assert manifest["completeness"] == "partial"
            snapshots[gen] = (archive, snap, pending, ledger, output, alarm)
            print(json.dumps({"capture": gen, "seconds": round(time.monotonic() - started, 2),
                              "bytes": archive.stat().st_size, "paused": len(people)}), flush=True)
        finally:
            barrier.release(lease)
            for person in people:
                person.resume()

    for gen in (2, 1):
        started = time.monotonic()
        archive, snap, pending, ledger, output, alarm = snapshots[gen]
        with verify_archive(archive, key) as verified:
            with pytest.raises(ManifestError):
                require_complete_archive(verified.manifest)
            target, _ = pg["start_container"]("fxrec-test-dst-" + secrets.token_hex(5), secrets.token_urlsafe(24))
            marker = work / f"allow{gen}"
            write_allow_marker(marker, pg_target_identity(target, run_id=pg["run_id"])["fingerprint"])
            PostgresAdapter(target, run_id=pg["run_id"]).restore(
                verified, allow_marker_file=marker, allow_partial_drill=True,
            )
            restored_ledger = _pg_rows(target, "cutoff_events")
            restored_output = _pg_rows(target, "delivery_cutoff")
            assert restored_ledger == ledger and restored_output == output
            assert _pg_rows(target, "alarm_cutoff") == alarm
            local = work / f"local{gen}"
            credentials = work / f"identity{gen}"
            SpoolAdapter().restore(verified, dest_root=local, allow_partial_drill=True)
            ConfigIdentityAdapter().restore(verified, dest_root=credentials, allow_partial_drill=True)
            assert (credentials / "config_identity/identity.bin").read_bytes() == identity.read_bytes()
            with sqlite3.connect(local / "spool/spool.sqlite") as db:
                spool_rows = list(db.execute("SELECT uid,digest FROM pending ORDER BY uid"))
            db.close()
            assert spool_rows == sorted(pending)
            restored_snap = history.restore(verified, gen)
            assert restored_snap == snap
            restored_queue = broker.restore(verified, gen)
            assert restored_queue == queue
            recorded = _rows(restored_snap)
            result = reconcile_events(
                recorded=Inventory(tuple(recorded)), queue=Inventory(tuple(restored_queue)),
                spool=Inventory(tuple(spool_rows)), expected=Inventory(tuple(restored_ledger.items())),
                outbox=restored_output,
            )
            assert result["suppress"] == (recorded[0][0],)
            assert result["review"] == (queue[1][0],)
            assert result["overlap"] == (queue[0][0],)
            assert len(result["pending_ingest"]) == 6 + gen
            print(json.dumps({"restore": gen, "seconds": round(time.monotonic() - started, 2),
                              "unique": len(restored_ledger), "alarm": alarm["process"],
                              **{k: len(v) for k, v in result.items()}}), flush=True)


@pytest.mark.skipif(os.environ.get("FACTORIX_COORDINATED_DRILL") != "1", reason="opt-in synthetic cold restore")
def test_two_generations(pg_stack, tmp_path):
    with TemporaryDirectory(prefix="cold-", dir=tmp_path) as directory:
        _isolated_run(pg_stack, Path(directory))


def _isolated_run(pg_stack, tmp_path):
    history = History(tmp_path)
    broker = Broker(tmp_path)
    try:
        history.start()
        broker.start()
        _run_generations(pg_stack, tmp_path, history, broker)
    finally:
        try:
            rmq._cleanup_run(broker.run, broker.volumes, broker.networks)
        finally:
            assert td._cleanup(history.created, history.tag) == []
