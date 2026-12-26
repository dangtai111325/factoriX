"""v1.0.0 sender sources and current Center, rolling Edge replacement on isolated PG."""
import asyncio
import json
import os
import socket
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from apps.center.tests.integration import test_edge_review_integration as review
from apps.center.tests.integration import test_live_wss_tls_pg_e2e as live
from apps.center.tests.integration import test_live_wss_two_edge_scope_e2e as two
from apps.center.tests.integration.test_replication_network_history import batch
from apps.center.tests.integration.test_replication_network_profiles import Relay, installation
from factorix.application.fleet import service
from factorix.application.fleet.endpoint_policy import fetch_peer_json
from factorix.platform.errors import AppError
from factorix.platform.security import decrypt_secret
from factorix.platform.settings import get_settings

OLD_REVISION = "10ccb4372d51a166b3880204dab10574f2b30eb1"


class Worker:
    def __init__(self, url, label):
        self.url, self.label = url, label
        self.context = self.send = None

    async def start(self, version):
        assert self.context is None
        root = "/tmp/m-old-source" if version == "old" else "/repo"
        base_env = review._child_python_env()
        base_env["PYTHONPATH"] = os.pathsep.join(str(Path(root, path)) for path in review._SOURCE_ROOTS)
        guard = (
            "from factorix.transport.background import live_worker as worker_module\n"
            "from factorix_core.contracts import replication_live as protocol_module\n"
            f"assert worker_module.__file__.startswith({root!r} + '/')\n"
            f"assert protocol_module.__file__.startswith({root!r} + '/')\n"
        )
        with patch.object(review, "_child_python_env", return_value=base_env), \
             patch.object(two, "_EDGE_WORKER_SCRIPT", guard + two._EDGE_WORKER_SCRIPT):
            context = two._edge_worker(self.url, self.label)
            self.send = await context.__aenter__()
            self.context = context

    async def stop(self):
        if self.context is not None:
            context, self.context = self.context, None
            await context.__aexit__(None, None, None)

    async def __call__(self, command):
        await self.send(command)


@asynccontextmanager
async def old_worker(url, label):
    worker = Worker(url, label)
    await worker.start("old")
    try:
        yield worker
    finally:
        await worker.stop()


def lose_first_snapshot_ack(script, marker):
    """Drop one outbound post-commit ACK at the synthetic Center, inside its own ASGI scope."""
    wrapper = """
import json
from pathlib import Path
from starlette.websockets import WebSocketDisconnect
from factorix_core.contracts.replication_live import decode_live_message, SnapshotAck

production_app = app
dropped_ack = False

async def app(scope, receive, send):
    async def send_or_disconnect(message):
        global dropped_ack
        if message['type'] == 'websocket.send' and not dropped_ack and message.get('bytes'):
            if isinstance(decode_live_message(message['bytes']), SnapshotAck):
                dropped_ack = True
                Path(MARKER).write_text('snapshot-committed-before-reply')
                await send({'type': 'websocket.close', 'code': 1012})
                raise WebSocketDisconnect(1012)
        await send(message)
    await production_app(scope, receive, send_or_disconnect)
"""
    return script.replace("from factorix.transport.app import app",
                          "from factorix.transport.app import app\n" + wrapper.replace("MARKER", repr(str(marker))))


@pytest.mark.asyncio
async def test_old_senders_upgrade_and_rotation_preserve_pairing(tmp_path, monkeypatch):
    if os.environ.get("FACTORIX_M_NETWORK_PROFILE") != "mixed":
        pytest.skip("requires an explicit immutable old sender source fixture")
    assert os.environ["FACTORIX_M_OLD_REVISION"] == OLD_REVISION
    marker = tmp_path / "ack-dropped"
    monkeypatch.setattr(live, "_CENTER_SERVER_SCRIPT", lose_first_snapshot_ack(live._CENTER_SERVER_SCRIPT, marker))
    relay = Relay()
    async with installation(tmp_path, monkeypatch, relay, with_history=True, worker_factory=old_worker) as (edges, center, tid):
        seq = 1
        base_url = make_url(os.environ["FACTORIX_DATABASE_URL"])

        async def identity():
            out = {}
            for label, (node, db, _, mapped) in edges.items():
                trust = await db.fetchrow("""
                    SELECT id, credential_id, key_version, live_transport
                    FROM peer_trust WHERE tenant_id=$1 AND direction='EDGE_TO_CENTER' AND state='ACTIVE'
                """, node["tid"])
                fleet = await center.fetchrow("""
                    SELECT f.id, f.enrollment_state, t.credential_id, t.key_version, t.live_transport
                    FROM fleet_installations f JOIN peer_trust t ON t.fleet_installation_id=f.id
                    WHERE f.tenant_id=$1 AND f.origin_installation_id=$2 AND t.state='ACTIVE'
                """, tid, node["inst"])
                if trust is None or fleet is None:
                    return {}
                if (trust["live_transport"] != "WSS_V1" or fleet["live_transport"] != "WSS_V1"
                        or fleet["enrollment_state"] != "CONFIRMED" or trust["credential_id"] != fleet["credential_id"]):
                    return {}
                out[label] = (fleet["id"], fleet["credential_id"], fleet["key_version"], mapped)
            return out

        async def stage(name):
            nonlocal seq
            seq += 1
            expected = {}
            for label, (node, db, send, mapped) in edges.items():
                uid = f"rolling-{seq}-{label}"
                stamp = datetime.now(timezone.utc)
                await two._commit_latest(db, node, "temp", value=float(seq), seq=seq, event_uid=uid,
                                         observation_id=uuid4(), source=stamp, acquired=stamp, received=stamp)
                await two._send_dirty(send, node, "temp")
                expected[mapped] = {"event_uid": uid, "source_sequence": seq, "origin_installation_id": node["inst"]}
            await live._wait_until(lambda: two._rows_ready(center, tid, expected), timeout=45,
                                   failure=f"{name}: both origin checkpoints must reach committed sequence")
            await live._wait_until(identity, timeout=45, failure=f"{name}: scope, pairing, and WSS mode")
            state = await identity()
            print("M_MIXED " + json.dumps({"stage": name, "latest_sequence": seq,
                                           "actual_wss_origins": len(state),
                                           "credential_versions": {label: item[2] for label, item in state.items()}},
                                          sort_keys=True), flush=True)
            return state

        generations = {label: uuid4() for label in edges}

        async def durable_checkpoints(sequence):
            for label, (node, db, _, _) in edges.items():
                # The versioned WSS sender and the durable history checkpoint have separate state.
                peer = await db.fetchrow("""
                    SELECT peer_endpoint, peer_tls_fingerprint, encrypted_token FROM peer_trust
                    WHERE tenant_id=$1 AND direction='EDGE_TO_CENTER' AND state='ACTIVE'
                """, node["tid"])
                token = decrypt_secret(get_settings().data_key, bytes(peer["encrypted_token"]))
                start_time = datetime.now(timezone.utc) - timedelta(seconds=1)
                payload = batch(generations[label], node["signals"]["temp"], sequence, 1, start_time)
                status, response, _ = await fetch_peer_json(
                    peer["peer_endpoint"], "/api/v1/replication/ingest/batch", method="POST", json_body=payload,
                    headers={"Authorization": f"Bearer {token}"}, expected_fingerprint=peer["peer_tls_fingerprint"])
                assert status == 200
                assert response["results"][0]["status"] == "RECEIVED"
                assert response["received_checkpoints"][f"signal_operational:{generations[label]}"] == sequence

        initial = await stage("two_v1.0.0_senders")
        assert marker.read_text() == "snapshot-committed-before-reply"
        await durable_checkpoints(1)
        for label in edges:
            worker = edges[label][2]
            await worker.stop()
            await worker.start("current")
            assert await stage("upgrade_" + label) == initial

        # Request a production credential rotation, then let the production heartbeat deliver and confirm it.
        _, edge_a, worker_a, _ = edges["a"]
        center_name = await center.fetchval("SELECT current_database()")
        edge_name = await edge_a.fetchval("SELECT current_database()")
        center_engine = create_async_engine(base_url.set(database=center_name))
        edge_engine = create_async_engine(base_url.set(database=edge_name))
        try:
            async with AsyncSession(center_engine) as session:
                await service.rotate_fleet_credential(session, tenant_id=tid, actor_id=uuid4(), fleet_id=initial["a"][0])
                await session.commit()
            async def rotated():
                async with AsyncSession(edge_engine) as session:
                    await service.send_edge_heartbeat_once(session)
                    await session.commit()
                current = await identity()
                return bool(current and current["a"][2] == initial["a"][2] + 1)
            await live._wait_until(rotated, timeout=45, interval=1, failure="rotated credential was not confirmed")
            await worker_a.stop()
            await worker_a.start("current")
            after = await stage("restart_after_rotation")
            await durable_checkpoints(2)
            print("M_MIXED durable_checkpoints_contiguous_after_restart=2,2", flush=True)
            assert after["b"] == initial["b"]
            assert after["a"][0] == initial["a"][0] and after["a"][3] == initial["a"][3]
            assert after["a"][1] != initial["a"][1] and after["a"][2] == initial["a"][2] + 1

            # The synthetic Edge workers initiate outbound transfers and publish no reverse service.
            # A bound, non-listening fixture socket guarantees a refused candidate address for the probe.
            async def heartbeat(label):
                db = edges[label][1]
                dbname = await db.fetchval("SELECT current_database()")
                engine = create_async_engine(base_url.set(database=dbname))
                try:
                    async with AsyncSession(engine) as local:
                        assert await service.send_edge_heartbeat_once(local)
                        await local.commit()
                finally:
                    await engine.dispose()

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reverse_address:
                reverse_address.bind(("127.0.0.1", 0))
                async def direct_probe():
                    async with AsyncSession(center_engine) as local:
                        with pytest.raises(AppError) as denial:
                            await service.probe_edge(local, host="127.0.0.1", port=reverse_address.getsockname()[1])
                        assert denial.value.code == "PEER_UNREACHABLE"

                started = datetime.now(timezone.utc)
                await asyncio.gather(direct_probe(), heartbeat("a"), heartbeat("b"),
                                     stage("outbound_live_during_reverse_probe"), durable_checkpoints(3))
                async with AsyncSession(center_engine) as local:
                    for fleet_id, _, _, _ in after.values():
                        row = await service.get_fleet_edge(local, tenant_id=tid, fleet_id=fleet_id)
                        assert row["link_status"] == "ONLINE" and row["last_seen_at"] >= started
                print("M_OUTBOUND reverse=PEER_UNREACHABLE heartbeat_online=2 live=2 receipt_checkpoint=3,3", flush=True)
        finally:
            await center.execute("DELETE FROM replication_inbox WHERE tenant_id=$1", tid)
            await center.execute("DELETE FROM replication_checkpoints WHERE tenant_id=$1", tid)
            await edge_engine.dispose()
            await center_engine.dispose()
