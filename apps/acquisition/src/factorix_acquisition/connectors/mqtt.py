"""MQTT subscriber bridged into asyncio. This client never publishes.

paho runs its network loop in a background thread. ``on_message`` stamps the arrival
time there and hands the message to the event loop with ``call_soon_threadsafe``; no
code in the event loop ever blocks on a thread primitive. Each consumer owns a bounded
``MqttListener`` queue. The subscribed topic set is the union of the consumers' topics and
can change without rebuilding the client. For explicitly configured ALL_EVENTS
sessions the network thread admits only one packet at a time and waits for
the shared durable sink before PUBACK. The asyncio loop never waits on the thread.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import logging
import re
import ssl
import time
from typing import Any, Awaitable, Callable

import paho.mqtt.client as mqtt

from factorix.domain.network import AllowedEndpoint, assert_allowed
from factorix_acquisition.aio import bounded
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.timeutil import from_epoch

logger = logging.getLogger(__name__)

# MQTT 3.1.1 CONNACK 4/5 and MQTT 5 reason codes for rejected credentials.
_AUTH_CODES = {4, 5, 134, 135}
# Persistent session (clean_session=False / MQTT 5 clean_start=False): the broker keeps the
# subscriptions and queues QoS>=1 messages while the client is away, so a reconnect does not lose
# them. MQTT 5 sessions expire after this many seconds without the client.
SESSION_EXPIRY_S = 3600
RECONNECT_MIN_S = 1
RECONNECT_MAX_S = 10

Message = tuple[str, Any, str, str]  # (topic, decoded JSON payload, arrival time ISO, payload text as received)


def _invalid_constant(value: str) -> None:
    raise ValueError("Non-JSON constant")


def _unique_properties(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("Ambiguous event properties")
    return document


def _cloud_event_key(message: mqtt.MQTTMessage, payload: Any, mqtt5: bool) -> bytes | None:
    """Recognize only explicitly signalled, structured JSON CloudEvents.

    Neither the packet identifier nor DUP identifies a source event. Hash
    exact bytes (including source and id) so even an ID collision with
    changed content keeps both measurements. No source metadata is logged.
    """
    if message.qos != 1 or not isinstance(payload, dict) or payload.get("specversion") != "1.0":
        return None
    if mqtt5:
        media = getattr(getattr(message, "properties", None), "ContentType", None)
        if not isinstance(media, str) or not re.fullmatch(
            r'application/cloudevents\+json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?',
            media.strip(), re.IGNORECASE,
        ):
            return None
    elif payload.get("fxdedupe") is not True:
        # MQTT 3.1.1 has no Content Type. Require explicit producer opt-in.
        return None
    # Bound the extra validation pass, preserving ordinary admission above it.
    if len(message.payload) > 256 * 1024 or "data" not in payload or "data_base64" in payload:
        return None
    for name, limit in (("source", 1024), ("id", 256), ("type", 256)):
        value = payload.get(name)
        if not isinstance(value, str) or not 0 < len(value) <= limit or value.strip() != value or not value.isprintable():
            return None
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9+.\-]*:\S+", payload["source"]):
        return None
    try:
        # Reject duplicate names and non-JSON constants in the identity path
        # only. A failed check falls back to ordinary durable admission.
        json.loads(message.payload, object_pairs_hook=_unique_properties, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        return None
    h = hashlib.sha256(b"mqtt-ce-v1\0")
    h.update(message.topic.encode("utf-8"))
    h.update(b"\0")
    h.update(message.payload)
    return h.digest()


def has_topic_wildcard(topic: str) -> bool:
    return "+" in topic or "#" in topic


class MqttListener:
    """A bounded queue of messages for one consumer. Oldest messages drop when full."""

    def __init__(self, maxsize: int = 10_000, topics: list[str] | None = None) -> None:
        self.queue: asyncio.Queue[Message] = asyncio.Queue(maxsize=maxsize)
        self.topics = tuple(topics or ())
        self._exact = frozenset(t for t in self.topics if not has_topic_wildcard(t))
        self._wildcards = tuple(t for t in self.topics if has_topic_wildcard(t))
        self.dropped = 0

    def put(self, item: Message) -> None:
        if self.topics and item[0] not in self._exact:
            if not any(mqtt.topic_matches_sub(sub, item[0]) for sub in self._wildcards):
                return
        if self.queue.full():
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            self.dropped += 1
        self.queue.put_nowait(item)

    def drain_nowait(self) -> list[Message]:
        items: list[Message] = []
        while True:
            try:
                items.append(self.queue.get_nowait())
            except asyncio.QueueEmpty:
                return items


class MqttConnector:
    can_write = False

    def __init__(
        self,
        host: str,
        port: int,
        allowlist: list[AllowedEndpoint],
        client_id: str,
        username: str | None = None,
        password: str | None = None,
        keepalive: int = 60,
        clean_session: bool = True,
        tls: bool = False,
        ca_pem: str | None = None,
        tls_insecure: bool = False,
        protocol_version: str = "3.1.1",
        store_events: Callable[..., Awaitable[int | tuple[int, int]]] | None = None,
    ) -> None:
        assert_allowed(host, port, allowlist, scheme="mqtt")
        self.host = host
        self.port = port
        self.client_id = client_id
        self.keepalive = max(5, min(int(keepalive or 60), 3600))
        self.clean_session = bool(clean_session)
        self.username = username or None
        self.password = password
        self.protocol_version = mqtt.MQTTv5 if str(protocol_version).strip() in {"5", "5.0"} else mqtt.MQTTv311
        self.tls = bool(tls)
        self.tls_insecure = bool(tls_insecure)
        self.store_events = store_events
        if store_events is not None and (self.clean_session or not self.client_id):
            raise ConnectorError("CONFIG", "ALL_EVENTS requires a persistent MQTT session with a stable client ID.")
        self._event_task: asyncio.Task[Any] | None = None
        self.preserve_subscriptions = False
        self.durable_rows = 0
        self.deduplicated_rows = 0
        self.event_errors = 0
        self.redeliveries = 0
        # A DUP flag says the broker tried delivery before, not that we previously stored it.
        self.durable_rows_with_dup_flag = 0
        self.unprotected = 0
        self.coalesced = 0
        self._previous_drops = 0
        self.client = self._build_client(client_id, ca_pem)

        self.state = "DOWN"
        self.down_since: float | None = time.monotonic()
        self.last_error_code: str | None = None
        self.last_error: str | None = None
        self.last_message_at: str | None = None
        self.connects = 0
        self.disconnects = 0
        self.session_present: bool | None = None
        self.messages = 0
        self.decode_errors = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._listeners: list[MqttListener] = []
        self._topics_by_owner: dict[str, dict[str, int]] = {}
        self._requested: dict[str, int] = {}
        self._subscribed: dict[str, int] = {}
        self._waiting_suback: dict[str, tuple[int, int]] = {}
        self._rejected: dict[str, str] = {}
        self._subscription_event = asyncio.Event()
        self.subscription_revision = 0
        self._started = False
        self._connected_event: asyncio.Event | None = None

    def _build_client(self, client_id: str, ca_pem: str | None) -> mqtt.Client:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=self.protocol_version,
            manual_ack=self.store_events is not None,
            clean_session=self.clean_session if self.protocol_version != mqtt.MQTTv5 else None,
        )
        if self.username:
            client.username_pw_set(self.username, self.password or None)
        if self.tls:
            if ca_pem:
                try:
                    # No temporary file to leak on construction failure.
                    context = ssl.create_default_context(cadata=ca_pem)
                    context.minimum_version = ssl.TLSVersion.TLSv1_2
                    client.tls_set_context(context)
                except (ssl.SSLError, OSError, ValueError):
                    raise ConnectorError("SECURITY", "The configured MQTT CA certificate is invalid.") from None
            else:
                client.tls_set()
            if self.tls_insecure:
                client.tls_insecure_set(True)
        client.reconnect_delay_set(min_delay=RECONNECT_MIN_S, max_delay=RECONNECT_MAX_S)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_connect_fail = self._on_connect_fail
        client.on_message = self.on_message
        client.on_subscribe = self._on_subscribe
        return client

    def add_listener(self, topics: list[str] | None = None, maxsize: int = 10_000) -> MqttListener:
        listener = MqttListener(maxsize=maxsize, topics=topics)
        self._listeners.append(listener)
        return listener

    def remove_listener(self, listener: MqttListener) -> None:
        if listener in self._listeners:
            self._previous_drops += listener.dropped
            self._listeners.remove(listener)

    @property
    def queue_length(self) -> int:
        return sum(listener.queue.qsize() for listener in self._listeners)

    @property
    def dropped(self) -> int:
        return self._previous_drops + sum(listener.dropped for listener in self._listeners)

    @property
    def durable_pending(self) -> bool:
        return self._event_task is not None

    def set_topics(self, owner: str, topics: list[tuple[str, int]]) -> None:
        if topics:
            self._topics_by_owner[owner] = {topic: max(0, min(int(qos), 2)) for topic, qos in topics}
        else:
            self._topics_by_owner.pop(owner, None)
        self._apply_subscriptions()

    def wanted_topics(self) -> dict[str, int]:
        wanted: dict[str, int] = {}
        for topics in self._topics_by_owner.values():
            for topic, qos in topics.items():
                wanted[topic] = max(qos, wanted.get(topic, 0))
        return wanted

    def _clear_subscriptions(self) -> None:
        self._requested.clear()
        self._subscribed.clear()
        self._waiting_suback.clear()
        self._rejected.clear()
        self.subscription_revision += 1
        self._subscription_event.set()

    def _apply_subscriptions(self) -> None:
        if self.state != "UP":
            return
        wanted = self.wanted_topics()
        removed = [topic for topic in self._requested if topic not in wanted]
        added = [(topic, qos) for topic, qos in wanted.items() if self._requested.get(topic) != qos]
        if not removed and not added:
            return
        self.subscription_revision += 1
        for topic in removed + [name for name, _ in added]:
            self._subscribed.pop(topic, None)
            self._waiting_suback.pop(topic, None)
            self._rejected.pop(topic, None)
        if removed:
            self.client.unsubscribe(removed)
        if added:
            rc, mid = self.client.subscribe(added)
            for index, (topic, _) in enumerate(added):
                if rc == mqtt.MQTT_ERR_SUCCESS and mid is not None:
                    self._waiting_suback[topic] = (mid, index)
                else:
                    self._rejected[topic] = "request not sent"
        self._requested = wanted
        self._subscription_event.set()

    def _on_subscribe(self, client: Any, userdata: Any, mid: int, codes: Any, properties: Any = None) -> None:
        del client, userdata, properties
        self._call(self._suback, mid, [int(getattr(item, "value", item)) for item in codes])

    def _suback(self, mid: int, codes: list[int]) -> None:
        # The network thread posts callbacks to this loop. An ACK for an old
        # filter set must not satisfy its replacement or a different owner.
        for topic, (pending_mid, index) in list(self._waiting_suback.items()):
            if pending_mid != mid:
                continue
            del self._waiting_suback[topic]
            code = codes[index] if index < len(codes) else None
            if code in (0, 1, 2):
                self._subscribed[topic] = code
            else:
                self._rejected[topic] = f"0x{code:02X}" if code is not None else "missing reason"
        self._subscription_event.set()

    async def wait_subscribed(self, topics: list[str], timeout_s: float = 3.0) -> dict[str, int]:
        """Return actual granted QoS per filter only after the broker acknowledges each one."""
        try:
            async with asyncio.timeout(timeout_s):
                while True:
                    if self.state != "UP":
                        raise ConnectorError("NETWORK", "MQTT disconnected while waiting for SUBACK.")
                    failed = [topic for topic in topics if topic in self._rejected]
                    if failed:
                        message = ", ".join(f"{topic} ({self._rejected[topic]})" for topic in failed[:3])
                        raise ConnectorError("SUBSCRIBE", f"MQTT refused {len(failed)} of {len(topics)} filters: {message}")
                    if all(topic in self._subscribed for topic in topics):
                        return {topic: self._subscribed[topic] for topic in topics}
                    self._subscription_event.clear()
                    await self._subscription_event.wait()
        except TimeoutError:
            raise ConnectorError("TIMEOUT", "MQTT broker did not acknowledge all filters (SUBACK).") from None

    async def start(self) -> None:
        if self._started:
            return
        self._loop = asyncio.get_running_loop()
        self._connected_event = asyncio.Event()
        try:
            if self.protocol_version == mqtt.MQTTv5:
                from paho.mqtt.packettypes import PacketTypes
                from paho.mqtt.properties import Properties

                props = Properties(PacketTypes.CONNECT)
                props.SessionExpiryInterval = 0 if self.clean_session else SESSION_EXPIRY_S
                self.client.connect_async(self.host, self.port, keepalive=self.keepalive, clean_start=self.clean_session, properties=props)
            else:
                self.client.connect_async(self.host, self.port, keepalive=self.keepalive)
        except (OSError, ValueError) as exc:
            raise ConnectorError("NETWORK", f"Cannot connect to MQTT broker {self.host}:{self.port}.") from exc
        self._started = True
        self.client.loop_start()

    async def wait_connected(self, timeout_s: float) -> None:
        if self.state == "UP":
            return
        assert self._connected_event is not None, "start() first"
        deadline = time.monotonic() + timeout_s
        while self.state != "UP":
            if self.state == "AUTH_FAILED":
                raise ConnectorError("AUTH", self.last_error or "MQTT broker rejected the credentials.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if self.last_error_code == "NETWORK":
                    raise ConnectorError("NETWORK", self.last_error or f"Cannot connect to MQTT broker {self.host}:{self.port}.")
                raise ConnectorError("TIMEOUT", f"MQTT broker {self.host}:{self.port} did not accept the connection in time.")
            self._connected_event.clear()
            try:
                await bounded(self._connected_event.wait(), timeout=min(remaining, 0.5))
            except asyncio.TimeoutError:
                continue

    async def close(self) -> None:
        if self._started:
            self._started = False
            if self._event_task is not None:
                self._event_task.cancel()
                await asyncio.gather(self._event_task, return_exceptions=True)
            self.client.disconnect()
            await asyncio.to_thread(self.client.loop_stop)
        self.state = "DOWN"
        self._clear_subscriptions()
        self._listeners.clear()

    def _call(self, callback: Any, *args: Any) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            logger.debug("MQTT message after event loop closed")

    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        del client, userdata, properties
        code = int(getattr(reason_code, "value", reason_code) or 0)
        present = getattr(flags, "session_present", None)
        self._call(self._connected, code, str(reason_code), present)

    def _on_connect_fail(self, client: mqtt.Client, userdata: Any) -> None:
        del client, userdata
        self._call(self._set_down, "NETWORK", f"Cannot connect to MQTT broker {self.host}:{self.port}.")

    def _on_disconnect(self, client: mqtt.Client, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        del client, userdata, flags, properties
        code = int(getattr(reason_code, "value", reason_code) or 0)
        if code != 0:
            self._call(self._set_down, "NETWORK", f"MQTT connection lost ({reason_code}).")

    async def _commit_packet(
        self, item: Message, invalid: bool, duplicate: bool, qos: int, event_key: bytes | None = None,
    ) -> bool:
        if not self._started or self.store_events is None:
            return False
        self._event_task = asyncio.current_task()
        if duplicate:
            self.redeliveries += 1
        if qos != 1:
            self.unprotected += 1
        try:
            if event_key is None:
                result = await self.store_events(item, invalid)
            else:
                result = await self.store_events(item, invalid, event_key=event_key)
            if isinstance(result, tuple):
                stored, duplicates = result
                self.deduplicated_rows += duplicates
            else:
                stored = result
            self.durable_rows += stored
            if duplicate:
                self.durable_rows_with_dup_flag += stored
            return self._started
        except Exception as exc:  # noqa: BLE001 - a failed handoff must not be acknowledged
            self._event_failed(type(exc).__name__)
            return False
        finally:
            self._event_task = None

    def _event_failed(self, reason: str) -> None:
        self.event_errors += 1
        logger.error("MQTT event was not acknowledged (%s)", reason)

    def on_message(self, client: Any, userdata: Any, message: mqtt.MQTTMessage) -> None:
        del userdata
        arrival = from_epoch(time.time())
        invalid = False
        try:
            raw = message.payload.decode("utf-8")
            payload = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError):
            self._call(self._decode_error, message.topic)
            invalid, raw, payload = True, "", None
        item = (message.topic, payload, arrival, raw)
        if self.store_events is not None:
            # This callback runs on Paho's network thread. Blocking only that
            # thread bounds admission to a single uncommitted packet. The
            # session must be persistent so a broken socket can redeliver it.
            loop = self._loop
            if not self._started or loop is None or loop.is_closed():
                return
            event_key = _cloud_event_key(message, payload, self.protocol_version == mqtt.MQTTv5)
            pending = asyncio.run_coroutine_threadsafe(
                self._commit_packet(item, invalid, bool(message.dup), message.qos, event_key), loop,
            )
            try:
                if not pending.result():
                    return
            except concurrent.futures.CancelledError:
                return
            if message.qos > 0 and client.ack(message.mid, message.qos) != mqtt.MQTT_ERR_SUCCESS:
                self._call(self._event_failed, "PUBACK send failed")
        if not invalid:
            self._call(self._dispatch, item)

    def _connected(self, code: int, text: str, session_present: bool | None = None) -> None:
        if code != 0:
            if code in _AUTH_CODES:
                self.state = "AUTH_FAILED"
                self.last_error_code = "AUTH"
                self.last_error = f"MQTT broker rejected the credentials ({text})."
            else:
                self._set_down("PROTOCOL", f"MQTT broker refused the connection ({text}).")
            if self._connected_event:
                self._connected_event.set()
            return
        if self.last_error_code is not None:
            logger.info(
                "MQTT %s:%s (client %s) connected again after: %s (session resumed: %s)",
                self.host,
                self.port,
                self.client_id,
                self.last_error,
                session_present,
            )
        self.connects += 1
        self.session_present = session_present
        self.down_since = None
        self.state = "UP"
        self.last_error_code = None
        self.last_error = None
        self._clear_subscriptions()
        self._apply_subscriptions()
        if self._connected_event:
            self._connected_event.set()

    def _set_down(self, code: str, text: str) -> None:
        self._clear_subscriptions()
        if self.state == "UP":
            self.disconnects += 1
            self.down_since = time.monotonic()
            logger.warning("MQTT %s:%s (client %s) went down: %s %s", self.host, self.port, self.client_id, code, text)
        elif self.down_since is None:
            self.down_since = time.monotonic()
        if self.state != "AUTH_FAILED" or code != "NETWORK":
            self.state = "DOWN"
        self.last_error_code = code
        self.last_error = text
        if self._connected_event:
            self._connected_event.set()

    def _decode_error(self, topic: str) -> None:
        self.decode_errors += 1
        if self.decode_errors == 1 or self.decode_errors % 1000 == 0:
            logger.warning("MQTT payload on %s is not UTF-8 JSON (%d so far)", topic, self.decode_errors)

    def _dispatch(self, item: Message) -> None:
        self.messages += 1
        self.last_message_at = item[2]
        for listener in list(self._listeners):
            listener.put(item)


async def capture(connector: MqttConnector, topic: str, seconds: float, max_messages: int, connect_timeout_s: float = 10.0) -> list[Message]:
    """Collect messages on ``topic`` for up to ``seconds`` (or ``max_messages``)."""
    if not topic or "\x00" in topic:
        raise ConnectorError("TOPIC", "Invalid MQTT topic.")
    listener = connector.add_listener(topics=[topic], maxsize=max(1, max_messages))
    owner = f"capture-{id(listener)}"
    try:
        await connector.start()
        await connector.wait_connected(connect_timeout_s)
        connector.set_topics(owner, [(topic, 1)])
        await connector.wait_subscribed([topic])
        messages: list[Message] = []
        deadline = time.monotonic() + seconds
        while len(messages) < max_messages:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                messages.append(await bounded(listener.queue.get(), timeout=remaining))
            except asyncio.TimeoutError:
                break
        return messages
    finally:
        connector.set_topics(owner, [])
        connector.remove_listener(listener)
