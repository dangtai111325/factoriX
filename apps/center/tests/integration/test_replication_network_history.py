"""Two-origin durable HTTPS history receipts while real WSS Live shares a bandwidth cap."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4

import pytest

from apps.center.tests.integration import test_live_wss_tls_pg_e2e as live
from apps.center.tests.integration import test_live_wss_two_edge_scope_e2e as two
from apps.center.tests.integration.test_replication_network_profiles import Relay, installation
from factorix.application.fleet.endpoint_policy import fetch_peer_json
from factorix.application.replication.catalog_export import canonical_hash


def batch(generation, source_id, first_seq, size, start_time):
    events = []
    for seq in range(first_seq, first_seq + size):
        payload = {"protocol_version": 1, "event_time": (start_time + timedelta(milliseconds=seq)).isoformat(),
                   "value": float(seq), "quality": "GOOD", "data_type": "float64"}
        events.append({"stream_kind": "signal_operational", "stream_generation": str(generation),
                       "source_kind": "signal", "origin_source_id": str(source_id), "seq": seq,
                       "event_key": f"{generation}-{seq}", "payload": payload,
                       "source_epoch": two.ACTIVE_EPOCH, "policy_revision": two.POLICY_REV,
                       "metadata_revision": two.CATALOG_REV, "content_hash": canonical_hash(payload)})
    return {"batch_id": str(uuid4()), "events": events}


@pytest.mark.asyncio
async def test_shared_link_history_receipts_and_live(tmp_path, monkeypatch):
    if os.environ.get("FACTORIX_M_NETWORK_PROFILE") != "history":
        pytest.skip("requires explicitly selected isolated history transport profile")
    relay = Relay()
    relay.share_bandwidth = True
    async with installation(tmp_path, monkeypatch, relay, with_history=True) as (edges, center, tenant):
        live_sequence = 1
        try:
            for cap in (5, 1):
                relay.bps = cap * 1_000_000
                queues = {label: asyncio.Queue() for label in edges}
                generations = {label: uuid4() for label in edges}
                starts = datetime.now(timezone.utc) - timedelta(minutes=5)
                counts = {label: 0 for label in edges}
                live_intervals = {label: [] for label in edges}
                done = asyncio.Event()
                n_batches, size = 20, 100

                async def monitor_live():
                    nonlocal live_sequence
                    deadline = monotonic()
                    while not done.is_set():
                        live_sequence += 1
                        for label, (node, db, send, mapped) in edges.items():
                            stamp = datetime.now(timezone.utc)
                            uid = f"live-{cap}-{label}-{live_sequence}"
                            await two._commit_latest(db, node, "temp", value=float(live_sequence), seq=live_sequence,
                                                     event_uid=uid, observation_id=uuid4(), source=stamp,
                                                     acquired=stamp, received=stamp)
                            started = monotonic()
                            await two._send_dirty(send, node, "temp")
                            expected = {mapped: {"event_uid": uid, "origin_installation_id": node["inst"],
                                                 "source_sequence": live_sequence}}
                            await live._wait_until(lambda: two._rows_ready(center, tenant, expected),
                                                   timeout=30, failure="Live did not progress alongside history")
                            live_intervals[label].append(round((monotonic() - started) * 1000, 1))
                        deadline += 1
                        try:
                            await asyncio.wait_for(done.wait(), timeout=max(0, deadline - monotonic()))
                        except TimeoutError:
                            pass

                async def submit(label):
                    node, db, _, _ = edges[label]
                    pin = await db.fetchval("SELECT peer_tls_fingerprint FROM peer_trust WHERE id=$1", node["trust"])
                    endpoint = await db.fetchval("SELECT peer_endpoint FROM peer_trust WHERE id=$1", node["trust"])
                    for _ in range(n_batches):
                        body = await queues[label].get()
                        status, result, _ = await fetch_peer_json(
                            endpoint, "/api/v1/replication/ingest/batch", method="POST", json_body=body,
                            headers={"Authorization": f"Bearer {node['token']}"}, expected_fingerprint=pin,
                            timeout_s=25)
                        assert status == 200
                        assert [r["status"] for r in result["results"]] == ["RECEIVED"] * size
                        expected = counts[label] + size
                        assert result["received_checkpoints"][f"signal_operational:{generations[label]}"] == expected
                        counts[label] = expected

                start = monotonic()
                byte_start = list(relay.bytes)
                generated_bytes = 0
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(monitor_live())
                    receivers = [tasks.create_task(submit(label)) for label in edges]
                    for index in range(n_batches):
                        await asyncio.sleep(max(0, start + index * 0.1 - monotonic()))
                        for label, (node, _, _, _) in edges.items():
                            body = batch(generations[label], node["signals"]["temp"], index * size + 1, size, starts)
                            generated_bytes += len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())
                            queues[label].put_nowait(body)
                    generated_s = monotonic() - start
                    # Let the limited link deliver complete batches from both origin queues.
                    async def started_both():
                        return all(counts.values())
                    await live._wait_until(started_both, timeout=20, failure="No durable receipt on limited link")
                    first_receipts = dict(counts)
                    at_restore = 2 * n_batches * size - sum(first_receipts.values())
                    assert at_restore > 0
                    capped_s = monotonic() - start
                    capped_bytes = [a - b for a, b in zip(relay.bytes, byte_start, strict=True)]
                    measured_mbps = capped_bytes[0] * 8 / capped_s / 1_000_000
                    assert measured_mbps <= cap * 1.05
                    relay.bps = 0
                    restore = monotonic()
                    await asyncio.gather(*receivers)
                    recovery = monotonic() - restore
                    done.set()

                for label, (node, _, _, _) in edges.items():
                    stored = await center.fetchrow("""
                        SELECT count(*) AS n, min(seq) AS lo, max(seq) AS hi,
                               count(DISTINCT event_key) AS unique_events,
                               count(*) FILTER (WHERE state='RECEIVED') AS durable
                        FROM replication_inbox WHERE tenant_id=$1 AND origin_installation_id=$2
                          AND origin_tenant_id=$3 AND stream_generation=$4 AND origin_source_id=$5
                    """, tenant, node["inst"], node["tid"], generations[label], node["signals"]["temp"])
                    assert tuple(stored) == (size * n_batches, 1, size * n_batches, size * n_batches, size * n_batches)
                    assert live_intervals[label]
                output = {"shared_cap_mbps": cap, "generated_events": n_batches * size * 2,
                          "generated_json_bytes": generated_bytes, "generation_s": round(generated_s, 3),
                          "measured_uplink_mbps": round(measured_mbps, 3),
                          "capped_window_s": round(capped_s, 3), "capped_tls_bytes": capped_bytes,
                          "receipted_before_restore": first_receipts, "remaining_at_restore": at_restore,
                          "catchup_to_durable_receipt_s": round(recovery, 3),
                          "final_receipts_by_origin": counts,
                          "actual_live_samples": {k: len(v) for k, v in live_intervals.items()},
                          "max_live_commit_to_center_ms": {k: max(v) for k, v in live_intervals.items()}}
                print("M_HISTORY " + json.dumps(output, sort_keys=True), flush=True)
        finally:
            await center.execute("DELETE FROM replication_inbox WHERE tenant_id=$1", tenant)
            await center.execute("DELETE FROM replication_checkpoints WHERE tenant_id=$1", tenant)
