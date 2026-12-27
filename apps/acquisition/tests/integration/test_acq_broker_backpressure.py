"""Real reject-publish NACKs on a dedicated ephemeral RabbitMQ topology."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import aio_pika
import pytest

from acq_int_helpers import assert_isolated_test_env, cleanup_broker_topology, delivered_observations, isolated_broker_cfg
from factorix.platform.broker import BrokerBackpressureError, RabbitMQPublisher, tenant_routing_key
from factorix_acquisition.jobs import build_specs
from factorix_acquisition.mapping import Sample
from factorix_acquisition.publisher import ObservationPublisher
from factorix_acquisition.spool import AcquisitionSpool


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["ram", "replay"])
async def test_queue_full_then_drain_retries_same_uid_without_fresh_input(tmp_path: Path, lane: str) -> None:
    _, amqp_url, mgmt_url, _ = assert_isolated_test_env()
    cfg = replace(isolated_broker_cfg(amqp_url, mgmt_url), max_length=1)
    tenant, connection, job, field, signal, resource = (str(uuid4()) for _ in range(6))
    spec = build_specs({
        "revision": 1,
        "connections": [{"id": connection, "tenant_id": tenant, "protocol": "mqtt", "status": "ACTIVE"}],
        "jobs": [{"id": job, "connection_id": connection, "mode": "SUBSCRIBE", "enabled": True}],
        "source_fields": [{"id": field, "acquisition_job_id": job, "address_json": {"topic": "t"}}],
        "signal_bindings": [{
            "source_field_id": field, "signal_id": signal, "tenant_id": tenant,
            "resource_id": resource, "data_type": "float64",
        }],
    })[job]
    # Force the bounded legacy queue for both paths without sleeping through the freshness window.
    old = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    broker = RabbitMQPublisher(cfg)
    spool = AcquisitionSpool(tmp_path / "spool.sqlite")
    pub = ObservationPublisher(None if lane == "replay" else broker, spool, background_replay=True)
    try:
        await broker.start()
        async with await aio_pika.connect(amqp_url, timeout=5) as conn:
            channel = await conn.channel()
            queue = await channel.get_queue(cfg.queue_name)
            # A quorum queue may briefly overshoot its limit. Wait for an actual NACK.
            accepted = 0
            for index in range(8):
                try:
                    await broker.publish_bytes(
                        payload=b"fill", routing_key=tenant_routing_key(UUID(tenant)), message_id=f"fill-{index}",
                    )
                except BrokerBackpressureError:
                    break
                accepted += 1
                await asyncio.sleep(0.05)
            else:
                pytest.fail("Dedicated quorum queue did not reject excess publishes")
            assert accepted > 0
            assert await pub.emit(spec, [Sample(field, 7.0, received_time=old)]) == 1
            if lane == "replay":
                uid = spool.pending(1)[0]["event_uid"]
                pub.set_broker(broker)
                assert await pub.replay.replay_once(1) == (0, False, True)
                assert pub.replay.controller.probe_pending and spool.pending_count() == 1
            else:
                uid = pub._fast_queue[0].event_uid
                assert await pub.flush_once() == (0, True)
                assert pub.fast_buffered == 1 and spool.pending_count() == 0
            assert pub.backpressure_events == 1 and pub.broker_ok and pub.gap_rejected == 0

            for _ in range(accepted):
                filler = await queue.get(timeout=5)
                assert filler is not None and filler.body == b"fill"
                await filler.ack()
            async with asyncio.timeout(15):
                if lane == "replay":
                    pub.replay.start()
                    while spool.pending_count():
                        await asyncio.sleep(0.05)
                else:
                    while pub.fast_buffered:
                        await pub.flush_once()
            message = await queue.get(timeout=5)
            assert message is not None
            assert [o.event_uid for o in delivered_observations(message)] == [uid]
            await message.ack()
            assert await queue.get(timeout=2, fail=False) is None
            assert not pub.ingest_backpressure and pub.published_fast + pub.published_replay == 1
    finally:
        await pub.replay.stop()
        await broker.close()
        spool.close()
        await cleanup_broker_topology(cfg)
