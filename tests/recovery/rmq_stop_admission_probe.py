"""Isolated Amqp stop-admission probe executed only inside the task-owned client container.

Connects to the synthetic task broker and real FactoriX RabbitMQConsumer/BrokerConfig/topology
helpers from the mounted clean source snapshot. Outputs only a bounded JSON receipt or safe
stage/error class, never DSN, credentials or raw server errors.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sys
import time
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5

import aio_pika
from pamqp.commands import Basic

from factorix.platform.broker import BrokerConfig, ConsumeOutcome, RabbitMQConsumer, tenant_routing_key
from tests.integration_guard import isolated_topology_names

STAGE = "init"


def _json_bytes(seq: int, run_id: str) -> bytes:
    return json.dumps({"run_id": run_id, "seq": seq, "synthetic": True}, sort_keys=True, separators=(",", ":")).encode()


async def main() -> int:
    global STAGE
    host = os.environ["FX_BROKER_HOST"]
    user = os.environ["FX_BROKER_USER"]
    password = os.environ["FX_BROKER_PASSWORD"]
    run_id = os.environ["FX_RUN_ID"]
    amqp_url = f"amqp://{quote(user, safe='')}:{quote(password, safe='')}@{host}:5672/"
    suffix = secrets.token_hex(5)
    cfg = BrokerConfig(
        amqp_url=amqp_url,
        **isolated_topology_names("stop", suffix),
        prefetch_count=2,
        consumer_concurrency=1,
        delivery_limit=5,
        confirm_timeout_s=5.0,
    )
    tenant_id = uuid5(NAMESPACE_URL, f"tenant:{run_id}:{suffix}")
    first_id, second_id = f"mid-{run_id}-a", f"mid-{run_id}-b"
    first_body, second_body = _json_bytes(1, run_id), _json_bytes(2, run_id)
    handler_called: list[str] = []
    first_entered = asyncio.Event()
    release_first = asyncio.Event()

    async def handler(message: aio_pika.abc.AbstractIncomingMessage) -> ConsumeOutcome:
        marker = str(message.message_id)
        handler_called.append(marker)
        if marker == second_id:
            # The stopping guard must prevent the second message from reaching the handler.
            return ConsumeOutcome.RETRY
        if marker != first_id or handler_called.count(first_id) != 1:
            return ConsumeOutcome.RETRY
        first_entered.set()
        await release_first.wait()
        return ConsumeOutcome.ACK

    consumer: RabbitMQConsumer | None = None
    pub_conn = None
    verify_conn = None
    stop_task: asyncio.Task[None] | None = None
    try:
        STAGE = "broker-ready"
        deadline = time.monotonic() + 90.0
        while True:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, 5672), timeout=2.0)
                writer.close()
                await writer.wait_closed()
                break
            except (OSError, asyncio.TimeoutError):
                if time.monotonic() >= deadline:
                    return 70
                await asyncio.sleep(0.5)

        STAGE = "consumer-start"
        consumer = RabbitMQConsumer(cfg, handler, queue_name=cfg.queue_name)
        await consumer.start()

        STAGE = "publish-confirm"
        pub_conn = await aio_pika.connect(amqp_url, timeout=10.0)
        pub_channel = await pub_conn.channel(publisher_confirms=True, on_return_raises=True)
        exchange = await pub_channel.declare_exchange(
            cfg.exchange_name, aio_pika.ExchangeType.TOPIC, durable=True, passive=True
        )
        routing_key = tenant_routing_key(tenant_id)
        for mid, body in ((first_id, first_body), (second_id, second_body)):
            msg = aio_pika.Message(
                body=body,
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                message_id=mid,
                content_type="application/json",
                headers={"x-event-uid": f"evt-{mid}"},
            )
            confirmation = await exchange.publish(msg, routing_key=routing_key, mandatory=True, timeout=5.0)
            if not isinstance(confirmation, Basic.Ack):
                return 71

        STAGE = "wait-two-inflight"
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if first_entered.is_set() and len(consumer._inflight_tasks) == 2:
                break
            await asyncio.sleep(0.01)
        if not first_entered.is_set() or len(consumer._inflight_tasks) != 2:
            return 72

        STAGE = "request-stop"
        stop_task = asyncio.create_task(consumer.stop(drain_timeout_s=5.0))
        deadline = time.monotonic() + 5.0
        while not consumer._stopping and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        if not consumer._stopping:
            return 73
        release_first.set()
        await asyncio.wait_for(stop_task, timeout=20.0)
        stop_task = None

        STAGE = "consumer-metrics"
        if consumer.metrics.consumed_ack != 1:
            return 74
        if consumer.metrics.consumed_retry != 0 or consumer.metrics.consumed_dlq != 0:
            return 75
        if consumer._inflight_tasks:
            return 76
        if handler_called != [first_id]:
            return 77

        STAGE = "verify-redelivery"
        verify_conn = await aio_pika.connect(amqp_url, timeout=10.0)
        verify_channel = await verify_conn.channel()
        deadline = time.monotonic() + 12.0
        legacy_queue = None
        counts = {}
        while time.monotonic() < deadline:
            legacy_queue = await verify_channel.declare_queue(cfg.queue_name, passive=True)
            dlq = await verify_channel.declare_queue(cfg.dlq_name, passive=True)
            live_q = await verify_channel.declare_queue(cfg.live_queue_name, passive=True)
            counts = {
                "legacy": int(legacy_queue.declaration_result.message_count or 0),
                "live": int(live_q.declaration_result.message_count or 0),
                "dlq": int(dlq.declaration_result.message_count or 0),
            }
            if counts == {"legacy": 1, "live": 0, "dlq": 0}:
                break
            await asyncio.sleep(0.05)
        if counts != {"legacy": 1, "live": 0, "dlq": 0}:
            return 78
        msg = await legacy_queue.get(no_ack=False, fail=False, timeout=5.0)
        if msg is None:
            return 79
        redelivered = bool(msg.redelivered)
        persisted_id = str(msg.message_id)
        persisted_body = bytes(msg.body)
        persisted_mode = int(msg.delivery_mode) if msg.delivery_mode is not None else 0
        await msg.ack()
        await asyncio.sleep(0.1)
        after_deadline = time.monotonic() + 8.0
        after_counts = {}
        while time.monotonic() < after_deadline:
            q_after = await verify_channel.declare_queue(cfg.queue_name, passive=True)
            dlq_after = await verify_channel.declare_queue(cfg.dlq_name, passive=True)
            live_after = await verify_channel.declare_queue(cfg.live_queue_name, passive=True)
            after_counts = {
                "legacy": int(q_after.declaration_result.message_count or 0),
                "live": int(live_after.declaration_result.message_count or 0),
                "dlq": int(dlq_after.declaration_result.message_count or 0),
            }
            if after_counts == {"legacy": 0, "live": 0, "dlq": 0}:
                break
            await asyncio.sleep(0.05)
        if after_counts != {"legacy": 0, "live": 0, "dlq": 0}:
            return 80
        if (persisted_id != second_id or persisted_body != second_body or redelivered is not True
                or persisted_mode != 2):
            return 81
        STAGE = "receipt"
        print(json.dumps({
            "status": "RMQ_STOP_ADMISSION_DRILL_PASS",
            "run_id": run_id,
            "queue_name": cfg.queue_name,
            "live_queue_name": cfg.live_queue_name,
            "dlq_name": cfg.dlq_name,
            "exchange_name": cfg.exchange_name,
            "published_message_ids": [first_id, second_id],
            "published_body_sha256": [
                hashlib.sha256(first_body).hexdigest(),
                hashlib.sha256(second_body).hexdigest(),
            ],
            "confirmed_publishes": 2,
            "handler_called_ids": handler_called,
            "consumer_metrics": {
                "acked": consumer.metrics.consumed_ack,
                "retry": consumer.metrics.consumed_retry,
                "dlq": consumer.metrics.consumed_dlq,
            },
            "persisted": {
                "message_id": persisted_id,
                "body_sha256": hashlib.sha256(persisted_body).hexdigest(),
                "redelivered": redelivered,
                "delivery_mode": persisted_mode,
            },
            "ready_counts_after_stop": counts,
            "ready_counts_after_ack": after_counts,
            "inflight_tasks_after_stop": len(consumer._inflight_tasks),
        }, sort_keys=True))
        return 0
    finally:
        if stop_task is not None and not stop_task.done():
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
        for conn in (verify_conn, pub_conn):
            if conn is not None:
                try:
                    await conn.close()
                except Exception:
                    pass
        if consumer is not None:
            try:
                await consumer.stop(drain_timeout_s=1.0)
            except Exception:
                pass


if __name__ == "__main__":
    code = 69
    try:
        code = asyncio.run(main())
    except BaseException as exc:
        print(f"PROBE_FAIL stage={STAGE} type={type(exc).__name__}", file=sys.stderr)
        code = 68
    if code != 0:
        print(f"PROBE_FAIL code={code} stage={STAGE}", file=sys.stderr)
    sys.exit(code)
