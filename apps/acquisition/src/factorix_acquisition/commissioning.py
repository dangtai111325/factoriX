"""Commissioning commands (connection test and capture).

Each command runs in its own task with fresh connectors, so a slow or silent source
never blocks acquisition. Field samples are reported by field key, the name the wizard
uses. Stage durations are measured per stage. Results report directly to the
PostgreSQL control plane via ``report_fn(job_id, body)``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse
from dataclasses import asdict
from uuid import uuid4

from factorix.domain.canonical import _validate_typed_value, normalize_value_type
from factorix.domain.observation import ObservationError
from factorix.domain.network import AllowedEndpoint, NetworkPolicyError, assert_allowed
from factorix_acquisition.aio import bounded
from factorix_acquisition.connectors import mqtt as mqtt_mod
from factorix_acquisition.connectors import ws as ws_mod
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.http_pull import HttpPullConnector
from factorix_acquisition.connectors.modbus import ModbusConnector
from factorix_acquisition.connectors.mqtt import MqttConnector
from factorix_acquisition.connectors.opcua import OpcUaConnector, from_config as opc_from_config
from factorix_acquisition.connectors.ws import WebSocketConnector
from factorix_acquisition.driver_registry import CaLookup, read_only_factory, resolve_ca
from factorix_acquisition.jobs import (
    DEFAULT_MODBUS_MERGE_GAP,
    as_connector_error,
    http_headers,
    http_read_plan,
    map_mqtt_messages,
    modbus_fields,
    mqtt_qos,
    mqtt_topic,
    opc_nodes,
    read_modbus,
    read_opc,
)
from factorix_acquisition.mapping import Sample, coerce, field_address, field_key, project_json
from factorix_acquisition.timeutil import now_iso

logger = logging.getLogger(__name__)

COMMAND_TIMEOUT_S = 28.0
SAMPLE_WAIT_S = 10.0
MAX_CAPTURE_BYTES = 65536


class Stages:
    """Stage results: PASSED, FAILED, NOT_APPLICABLE, NOT_TESTED and SKIPPED."""

    def __init__(self, names: list[str]) -> None:
        self.items = [{"stage": name, "status": "NOT_TESTED", "duration_ms": 0, "detail": ""} for name in names]
        self.by_name = {item["stage"]: item for item in self.items}
        self._mark = time.monotonic()

    def set(self, name: str, status: str, detail: str = "") -> None:
        item = self.by_name.get(name)
        now = time.monotonic()
        if item is None and status == "FAILED":
            item = {"stage": name, "status": "NOT_TESTED", "duration_ms": 0, "detail": ""}
            self.items.append(item)
            self.by_name[name] = item
        if item is not None:
            item["status"] = status
            item["detail"] = detail[:240]
            item["duration_ms"] = int((now - self._mark) * 1000)
        self._mark = now

    def fail_next(self, detail: str) -> None:
        for item in self.items:
            if item["status"] == "NOT_TESTED":
                self.set(item["stage"], "FAILED", detail)
                return

    @property
    def failed(self) -> dict[str, Any] | None:
        return next((item for item in self.items if item["status"] == "FAILED"), None)


def overall_status(passed: bool, stages: Stages, diagnostic: str) -> tuple[bool, str]:
    failed = stages.failed
    if passed and failed is None:
        return True, ""
    if failed is None:
        stages.fail_next(diagnostic or "The test stopped before this stage.")
        failed = stages.failed
        if failed is None:
            logger.error("Commissioning probe failed without a failing stage: %s", diagnostic)
            stages.items.append({"stage": "RESULT", "status": "FAILED", "duration_ms": 0, "detail": (diagnostic or "Test failed.")[:240]})
            failed = stages.items[-1]
    return False, diagnostic or str(failed.get("detail") or "") or "Test failed."


def _check_http_approval(job: dict[str, Any], methods: set[str]) -> None:
    approved = job.get("approved_post_version")
    if methods - {"GET", "POST"}:
        raise ConnectorError("CONFIG", "Only GET and explicitly approved read-only POST requests can be tested.")
    if "POST" in methods or approved is not None:
        if type(approved) is not int or approved < 1 or approved != job.get("connection_version"):
            raise ConnectorError("CONFIG", "Reopen this connection and confirm all POST paths are read-only before testing.")


def _http_label(method: str, path: str) -> str:
    # Do not record query values, fragments or embedded credentials.
    return f"{method} {urlparse(path).path[:150] or '/'}"


def _modbus_read_detail(reads: set[tuple[str, int]]) -> str:
    """Describe acknowledged blocks only, keeping every FC inside the 240-character stage."""
    details = []
    for area, function in (("coil", "FC01"), ("discrete", "FC02"), ("holding", "FC03"), ("input", "FC04")):
        units = sorted(unit for name, unit in reads if name == area)
        if units:
            detail = ", ".join(map(str, units[:5]))
            if len(units) > 5:
                detail += f" (+{len(units) - 5})"
            details.append(f"{function} read on unit(s) {detail}")
    return " | ".join(details)


def _key(item: dict[str, Any]) -> str:
    return field_key(item)


def _with_ids(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**item, "id": _key(item)} for item in fields]


def _json_safe(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return str(value)


def _sql_binding_samples(fields: list[dict[str, Any]], samples: list[Sample]) -> list[Sample]:
    """Apply the signal conversion and canonical bounds used after a driver read."""
    by_field = {_key(item): item for item in fields}
    checked = []
    for sample in samples:
        item = by_field[sample.field_id]
        target = normalize_value_type(str(item.get("data_type") or "float64"))
        value, quality, reason = coerce(target, sample.value, sample.quality, field_address(item))
        try:
            value = _validate_typed_value(target, value)
        except ObservationError as exc:
            value, quality, reason = None, "BAD", exc.code
        checked.append(Sample(sample.field_id, value, quality, sample.source_time, sample.reason or reason, sample.received_time))
    return checked


def _map_stage(stages: Stages, fields: list[dict[str, Any]], samples: list[Sample]) -> tuple[bool, dict[str, Any]]:
    result: dict[str, Any] = {}
    problems: list[str] = []
    by_id = {sample.field_id: sample for sample in samples}
    for item in fields:
        key = _key(item)
        sample = by_id.get(key)
        nullable = bool(field_address(item).get("nullable"))
        if sample is None:
            result[key] = None
            problems.append(f"{key}: no value")
        elif sample.quality == "BAD":
            result[key] = None
            problems.append(f"{key}: {sample.reason or 'BAD'}")
        else:
            result[key] = _json_safe(sample.value)
            if sample.value is None and not nullable and str(field_address(item).get("native_type") or "").lower() not in {"ascii", "string"}:
                problems.append(f"{key}: null (mark the field nullable if that is expected)")
    if problems:
        stages.set("MAP", "FAILED", f"{len(problems)} of {len(fields)} field(s) not mapped: " + "; ".join(problems[:5]))
        return False, result
    stages.set("MAP", "PASSED", f"{len(fields)} field(s) mapped")
    return True, result


ReportFn = Callable[[str, dict[str, Any]], Awaitable[Any]]


class Commissioner:
    def __init__(
        self,
        report: ReportFn,
        allowlist_for: Callable[[str, dict[str, Any]], list[AllowedEndpoint]],
        secret: Callable[[str], Awaitable[str]],
        ca_certificate: CaLookup | None = None,
    ) -> None:
        self.report = report
        self.allowlist_for = allowlist_for
        self.secret = secret
        self.ca_certificate = ca_certificate

    async def run(self, job: dict[str, Any]) -> None:
        command = str(job.get("command_type") or job.get("command") or "COMMISSION").upper()
        if command == "CAPTURE":
            await self._capture(job)
        elif command in {"QUERY_PREVIEW", "BROWSE"}:
            await self._driver_operation(job, command)
        else:
            await self._test(job)

    async def _driver_for(self, job: dict[str, Any]):
        protocol = str(job["protocol"])
        config = job.get("config_json") or {}
        ref = job.get("secret_ref")
        credential = await self.secret(str(ref)) if ref else None
        return await read_only_factory(protocol).build(
            protocol, config, self.allowlist_for(protocol, config), credential,
            str(job.get("tenant_id") or ""), self.ca_certificate,
        )

    async def _driver_operation(self, job: dict[str, Any], command: str) -> None:
        stage = "PREVIEW" if command == "QUERY_PREVIEW" else "BROWSE"
        stages = Stages([stage])

        async def execute():
            driver = await self._driver_for(job)
            try:
                if command == "QUERY_PREVIEW":
                    action = getattr(driver, "preview_query", None)
                    if action is not None:
                        return "preview", await action(job.get("source_config") or {}, limit=int(job.get("preview_limit") or 10))
                else:
                    action = getattr(driver, "browse", None)
                    if action is not None:
                        return "browse", await action(prefix=job.get("browse_filter"), limit=int(job.get("browse_limit") or 100))
                raise ConnectorError("UNSUPPORTED", "This connector does not support the requested operation.")
            finally:
                await driver.close()

        try:
            key, result = await bounded(execute(), timeout=COMMAND_TIMEOUT_S)
            stages.set(stage, "PASSED")
            body = {"status": "PASSED", "stages": stages.items, key: asdict(result)}
        except (ConnectorError, NetworkPolicyError, asyncio.TimeoutError) as exc:
            error = as_connector_error(exc)
            stages.set(stage, "FAILED", str(error))
            body = {"status": "FAILED", "stages": stages.items, "error_code": error.code, "diagnostic": str(error)}
        except Exception:
            stages.set(stage, "FAILED", "The connector could not complete the operation.")
            body = {"status": "FAILED", "stages": stages.items, "error_code": "INTERNAL", "diagnostic": "The connector could not complete the operation."}
        await self._report(job, body)

    async def _report(self, job: dict[str, Any], body: dict[str, Any]) -> None:
        if "_claimed_at" in job:
            body["_claimed_at"] = job["_claimed_at"]
        await self.report(str(job["id"]), body)

    # ------------------------------------------------------------------ test

    async def _test(self, job: dict[str, Any]) -> None:
        protocol = str(job.get("protocol") or "")
        mode = str(job.get("mode") or "FULL").upper()
        if mode == "CONNECTIVITY":
            names = ["REACH", "AUTH"]
        else:
            names = ["REACH", "AUTH", "SUBSCRIBE" if protocol in {"mqtt", "websocket"} else "READ", "SAMPLE", "MAP"]
        stages = Stages(names)
        samples: dict[str, Any] = {}
        error_code: str | None = None
        diagnostic = ""
        try:
            passed, samples = await bounded(self._probe(job, stages, mode), timeout=COMMAND_TIMEOUT_S)
        except asyncio.TimeoutError:
            passed = False
            error_code = "TIMEOUT"
            diagnostic = f"The test did not finish within {COMMAND_TIMEOUT_S:.0f} s."
            stages.fail_next(diagnostic)
        except Exception as exc:  # noqa: BLE001 - reported to the operator as a failed stage
            error = as_connector_error(exc)
            passed = False
            error_code = error.code
            diagnostic = str(error)
            stages.fail_next(diagnostic)
        passed, diagnostic = overall_status(passed, stages, diagnostic)
        if not passed:
            error_code = error_code or "FAILED"
        await self._report(
            job,
            {
                "status": "PASSED" if passed else "FAILED",
                "stages": stages.items,
                "error_code": None if passed else error_code,
                "diagnostic": "" if passed else diagnostic,
                "samples": samples,
            },
        )

    async def _probe(self, job: dict[str, Any], stages: Stages, mode: str) -> tuple[bool, dict[str, Any]]:
        protocol = str(job.get("protocol") or "")
        config = job.get("config_json") or {}
        fields = _with_ids(list(job.get("fields") or []))
        allow = self.allowlist_for(protocol, config)
        if protocol == "modbus_tcp":
            return await self._probe_modbus(config, fields, stages, mode, allow)
        if protocol == "opcua":
            return await self._probe_opc(job, config, fields, stages, mode, allow)
        if protocol == "mqtt":
            return await self._probe_mqtt(job, config, fields, stages, mode, allow)
        if protocol == "http":
            return await self._probe_http(job, config, fields, stages, mode, allow)
        if protocol == "websocket":
            return await self._probe_ws(job, config, fields, stages, mode, allow)
        driver = await self._driver_for(job)
        try:
            test = await driver.test_connection()
            for item in test.stages:
                if item.stage not in stages.by_name:
                    entry = {"stage": item.stage, "status": "NOT_TESTED", "duration_ms": 0, "detail": ""}
                    stages.items.append(entry)
                    stages.by_name[item.stage] = entry
                stages.set(item.stage, item.status, item.detail)
                stages.by_name[item.stage]["duration_ms"] = item.duration_ms
            if test.error_code:
                raise ConnectorError(test.error_code, "The device did not pass the protocol test.")
            if mode == "CONNECTIVITY":
                return stages.failed is None, {}
            if not fields:
                raise ConnectorError("FIELD_REQUIRED", "Configure a field before running a full test.")
            source = job.get("source_config") or {}
            timeout_ms = int(source.get("query_timeout_ms") or config.get("timeout_ms") or 3000)
            result = await driver.read_batch(fields, timeout_ms=timeout_ms, job_source_config=source)
            samples = [Sample(row.field_id, row.value, row.quality, row.source_time, row.error_code, row.acquired_at) for row in result]
            if protocol == "sql_database":
                if not samples:
                    stages.set("READ", "FAILED", "The Snapshot query returned no row. Check filters and parameters before retrying.")
                    return False, {}
                samples = _sql_binding_samples(fields, samples)
                stages.set("READ", "PASSED", "One Snapshot row read. Check Map fields for conversion results.")
            else:
                stages.set("READ", "PASSED" if any(sample.quality != "BAD" for sample in samples) else "FAILED")
            stages.set("SAMPLE", "PASSED" if samples else "FAILED")
            return _map_stage(stages, fields, samples)
        finally:
            await driver.close()

    async def _probe_modbus(self, config: dict[str, Any], fields: list[dict[str, Any]], stages: Stages, mode: str, allow: list[AllowedEndpoint]) -> tuple[bool, dict[str, Any]]:
        host = str(config["host"])
        port = int(config.get("port") or 502)
        timeout_s = max(int(config.get("timeout_ms") or 3000), 200) / 1000
        try:
            assert_allowed(host, port, allow)
        except NetworkPolicyError as exc:
            stages.set("REACH", "FAILED", str(exc))
            return False, {}
        # Interactive "Test read": priority lane of the endpoint scheduler, never behind a poll cycle.
        connector = ModbusConnector(host, port, timeout_s=timeout_s)
        connector.priority = True
        try:
            try:
                await connector.connect()
            except ConnectorError as exc:
                stages.set("REACH", "FAILED", str(exc))
                return False, {}
            stages.set("REACH", "PASSED", f"Connected to {host}:{port}")
            stages.set("AUTH", "NOT_APPLICABLE", "Modbus TCP has no authentication")
            if mode == "CONNECTIVITY":
                return True, {}
            if not fields:
                stages.set("READ", "FAILED", "No fields to read. Add at least one register.")
                return False, {}
            items, bad = modbus_fields(fields, config, key_by=_key)
            if not items:
                stages.set("READ", "FAILED", "No valid Modbus address to read.")
                return False, {}
            successful_reads: set[tuple[str, int]] = set()
            try:
                gap = int(config.get("merge_gap_registers", DEFAULT_MODBUS_MERGE_GAP))
                samples = await read_modbus(connector, items, merge_gap=gap, successful_reads=successful_reads)
            except ConnectorError as exc:
                stages.set("READ", "FAILED", str(exc))
                return False, {}
            samples = bad + samples
            stages.set("READ", "PASSED", _modbus_read_detail(successful_reads))
            good = [s for s in samples if s.quality != "BAD"]
            stages.set("SAMPLE", "PASSED" if good else "FAILED", f"Decoded {len(good)} of {len(fields)} field(s)")
            return _map_stage(stages, fields, samples)
        finally:
            await connector.close()

    async def _probe_opc(self, job: dict[str, Any], config: dict[str, Any], fields: list[dict[str, Any]], stages: Stages, mode: str, allow: list[AllowedEndpoint]) -> tuple[bool, dict[str, Any]]:
        endpoint = str(config["endpoint"])
        try:
            connector = await self._opc_connector(job, config, allow)
        except (ConnectorError, NetworkPolicyError) as exc:
            stages.set("REACH", "FAILED", str(exc))
            return False, {}
        try:
            await connector.ensure_connected()
        except ConnectorError as exc:
            if exc.code in {"AUTH", "SECURITY"}:
                stages.set("REACH", "PASSED", f"Reached {endpoint}")
                stages.set("AUTH", "FAILED", str(exc))
            else:
                stages.set("REACH", "FAILED", str(exc))
            await connector.close()
            return False, {}
        try:
            stages.set("REACH", "PASSED", f"Connected to {endpoint}")
            stages.set("AUTH", "PASSED", "Session activated as " + ("anonymous" if not config.get("username") else str(config["username"])))
            if mode == "CONNECTIVITY":
                return True, {}
            nodes, bad = opc_nodes(fields, key_by=_key)
            if not nodes:
                stages.set("READ", "FAILED", "No NodeId to read. Enter the node_id of each field.")
                return False, {}
            try:
                samples = bad + await read_opc(connector, nodes)
            except ConnectorError as exc:
                stages.set("READ", "FAILED", str(exc))
                return False, {}
            stages.set("READ", "PASSED", f"Read {len(nodes)} node(s) in one request")
            good = [s for s in samples if s.quality != "BAD"]
            stages.set("SAMPLE", "PASSED" if good else "FAILED", f"{len(good)} of {len(fields)} node(s) returned a value")
            return _map_stage(stages, fields, samples)
        finally:
            await connector.close()

    async def _opc_connector(self, job: dict[str, Any], config: dict[str, Any], allow: list[AllowedEndpoint]) -> OpcUaConnector:
        secret = await self.secret(str(job["secret_ref"])) if job.get("secret_ref") else None
        return opc_from_config(config, allow, secret)

    async def _mqtt_connector(self, job: dict[str, Any], config: dict[str, Any], allow: list[AllowedEndpoint], prefix: str) -> MqttConnector:
        password = None
        if not config.get("anonymous", True) and config.get("username") and job.get("secret_ref"):
            password = await self.secret(str(job["secret_ref"]))
        return MqttConnector(
            str(config["host"]),
            int(config.get("port") or 1883),
            allow,
            f"{prefix}-{uuid4().hex[:8]}",
            username=str(config.get("username") or "") or None,
            password=password,
            keepalive=int(config.get("keepalive") or 60),
            clean_session=True,
            tls=bool(config.get("tls", False)),
            ca_pem=await resolve_ca("mqtt", config, str(job.get("tenant_id") or ""), self.ca_certificate),
            tls_insecure=not bool(config.get("tls_verify", True)),
            protocol_version=str(config.get("protocol_version") or "3.1.1"),
        )

    async def _probe_mqtt(self, job: dict[str, Any], config: dict[str, Any], fields: list[dict[str, Any]], stages: Stages, mode: str, allow: list[AllowedEndpoint]) -> tuple[bool, dict[str, Any]]:
        host = str(config["host"])
        port = int(config.get("port") or 1883)
        try:
            connector = await self._mqtt_connector(job, config, allow, "fx-test")
        except NetworkPolicyError as exc:
            stages.set("REACH", "FAILED", str(exc))
            return False, {}
        try:
            try:
                await connector.start()
                await connector.wait_connected(10.0)
            except ConnectorError as exc:
                if exc.code == "AUTH":
                    stages.set("REACH", "PASSED", f"Reached {host}:{port}")
                    stages.set("AUTH", "FAILED", str(exc))
                else:
                    stages.set("REACH", "FAILED", str(exc))
                return False, {}
            stages.set("REACH", "PASSED", f"Connected to {host}:{port}")
            stages.set("AUTH", "PASSED", "Anonymous" if not config.get("username") else f"Accepted user {config['username']}")
            if mode == "CONNECTIVITY":
                return True, {}
            topics: dict[str, int] = {}
            for item in fields:
                topic = mqtt_topic(item, config)
                if topic:
                    topics[topic] = max(topics.get(topic, 0), mqtt_qos(item, config))
            if not topics:
                for topic in config.get("topics") or ([config["topic_filter"]] if config.get("topic_filter") else []):
                    topics[str(topic)] = mqtt_qos({}, config)
            if not topics:
                stages.set("SUBSCRIBE", "FAILED", "No topics configured")
                return False, {}
            listener = connector.add_listener(topics=list(topics))
            connector.set_topics("test", list(topics.items()))
            try:
                granted = await connector.wait_subscribed(list(topics))
            except ConnectorError as exc:
                stages.set("SUBSCRIBE", "FAILED", str(exc))
                return False, {}
            filters = ", ".join(f"{topic} QoS {qos}" for topic, qos in list(granted.items())[:3])
            stages.set("SUBSCRIBE", "PASSED", f"SUBACK accepted {len(granted)} filter(s): {filters}")
            messages: list[mqtt_mod.Message] = []
            seen: set[str] = set()
            deadline = time.monotonic() + SAMPLE_WAIT_S
            while len(seen) < len(topics):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    message = await bounded(listener.queue.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                messages.append(message)
                seen.update(t for t in topics if mqtt_mod.mqtt.topic_matches_sub(t, message[0]))
            if not messages:
                stages.set("SAMPLE", "FAILED", f"No message on {next(iter(topics))} within {SAMPLE_WAIT_S:.0f} s")
                return False, {}
            stages.set("SAMPLE", "PASSED", f"Received {len(messages)} message(s) on {len(seen)} of {len(topics)} topic(s)")
            if not fields:
                stages.set("MAP", "NOT_APPLICABLE", "No fields to map")
                return True, {"payload": _json_safe(messages[-1][1])}
            events, latest = map_mqtt_messages(fields, config, messages)
            newest: dict[str, Sample] = {sample.field_id: sample for sample in events}
            newest.update(latest)
            return _map_stage(stages, fields, list(newest.values()))
        finally:
            await connector.close()

    async def _probe_http(self, job: dict[str, Any], config: dict[str, Any], fields: list[dict[str, Any]], stages: Stages, mode: str, allow: list[AllowedEndpoint]) -> tuple[bool, dict[str, Any]]:
        base_url = str(config.get("base_url") or config.get("url") or "")
        auth = str(config.get("auth") or "none").lower()
        paths = http_read_plan(fields, config)
        if not paths:
            method = str(config.get("method") or "GET").upper()
            probe = auth_probe_path(job.get("test_path"), config.get("path")) if method == "GET" else str(job.get("test_path") or config.get("path") or "/")
            if probe:
                paths[(method, probe)] = []
        _check_http_approval(job, {method for method, _ in paths})
        trace = [{"request": _http_label(method, path), "status": "NOT_TESTED"} for method, path in paths]
        stage = stages.by_name["READ" if mode != "CONNECTIVITY" else "AUTH"]
        if trace:
            stage["http_paths"] = trace[:200]
            stage["http_path_count"] = len(trace)
        try:
            headers = await http_headers(config, job.get("secret_ref"), self.secret)
            connector = HttpPullConnector(
                base_url,
                allow,
                timeout_s=max(int(config.get("timeout_ms") or 5000), 200) / 1000,
                query=config.get("query") or None,
                rate_limit_per_min=config.get("rate_limit_per_min"),
            )
        except (ConnectorError, NetworkPolicyError) as exc:
            stages.set("REACH", "FAILED", str(exc))
            return False, {}
        try:
            if not paths:
                return await self._http_reach_only(connector, base_url, headers, auth, stages, mode)
            samples: list[Sample] = []
            documents: list[Any] = []
            for index, ((method, path), path_fields) in enumerate(paths.items()):
                route = trace[index]
                label = route["request"]
                pending = len(paths) - index - 1
                coverage = f"{index + 1}/{len(paths)} attempted, {pending} untested"
                try:
                    route["status"] = "STARTED"
                    document = await connector.request_json(
                        method, path, headers, body=config.get("body") if method == "POST" else None, max_wait_s=8.0,
                    )
                except asyncio.CancelledError:
                    route["status"] = "INTERRUPTED"
                    stages.set(stage["stage"], "FAILED", f"{label} interrupted. {coverage}.")
                    raise
                except ConnectorError as exc:
                    route["status"] = "FAILED"
                    detail = f"{label}: {exc} ({coverage})"
                    if index == 0:
                        if exc.code in {"NETWORK", "TIMEOUT", "REDIRECT", "RATE_LIMITED"}:
                            stages.set("REACH", "FAILED", detail)
                            return False, {}
                        stages.set("REACH", "PASSED", "HTTP endpoint reached")
                        if exc.code == "AUTH":
                            stages.set("AUTH", "FAILED", f"{detail}. Check the {auth_label(auth)}.")
                            return False, {}
                        if auth == "none":
                            stages.set("AUTH", "NOT_APPLICABLE", "No authentication configured")
                        else:
                            stages.set("AUTH", "SKIPPED", f"Not verified: {detail}")
                        stages.set("READ", "FAILED", detail)
                        return False, {}
                    if mode == "CONNECTIVITY":
                        stages.set("AUTH", "FAILED", detail)
                        return False, {}
                    samples.extend(Sample(_key(f), None, "BAD", None, exc.code) for f in path_fields)
                    continue
                route["status"] = "PASSED"
                documents.append(document)
                if index == 0:
                    stages.set("REACH", "PASSED", "HTTP endpoint reached")
                    if auth == "none":
                        stages.set("AUTH", "NOT_APPLICABLE", "No authentication configured")
                    else:
                        stages.set("AUTH", "PASSED", f"Accepted {auth_label(auth)} on {label}")
                if mode != "CONNECTIVITY":
                    samples.extend(project_json(path_fields, document, now_iso()))
            if mode == "CONNECTIVITY":
                return True, {}
            complete = len(documents) == len(paths)
            stages.set("READ", "PASSED" if complete else "FAILED", f"{len(documents)}/{len(paths)} succeeded. {coverage}.")
            stages.set("SAMPLE", "PASSED" if documents else "FAILED", "JSON body received" if documents else "No JSON body")
            if not fields:
                stages.set("MAP", "NOT_APPLICABLE", "No fields to map")
                return complete, {"response": _json_safe(documents[0])}
            return _map_stage(stages, fields, samples)
        finally:
            await connector.close()

    async def _http_reach_only(
        self, connector: HttpPullConnector, base_url: str, headers: dict[str, str], auth: str, stages: Stages, mode: str
    ) -> tuple[bool, dict[str, Any]]:
        try:
            await connector.get_json("", headers, max_wait_s=8.0)
        except ConnectorError as exc:
            if exc.code in {"NETWORK", "TIMEOUT", "REDIRECT", "RATE_LIMITED"}:
                stages.set("REACH", "FAILED", str(exc))
                return False, {}
            if exc.code == "AUTH":
                stages.set("REACH", "PASSED", f"Reached {base_url}")
                stages.set("AUTH", "FAILED", f"The source rejected the credential at {base_url}: {exc} Check the {auth_label(auth)}.")
                return False, {}
        stages.set("REACH", "PASSED", f"Reached {base_url}")
        if auth == "none":
            stages.set("AUTH", "NOT_APPLICABLE", "No authentication configured")
        else:
            stages.set("AUTH", "SKIPPED", "Not verified — add a data path")
        if mode != "CONNECTIVITY":
            stages.set("READ", "NOT_APPLICABLE", "No data path to read. Add a field or a test path.")
            stages.set("SAMPLE", "NOT_APPLICABLE", "No data path to read")
            stages.set("MAP", "NOT_APPLICABLE", "No fields to map")
        return True, {}

    async def _ws_connector(self, job: dict[str, Any], config: dict[str, Any], allow: list[AllowedEndpoint]) -> WebSocketConnector:
        headers = await http_headers(config, job.get("secret_ref"), self.secret)
        return WebSocketConnector(str(config.get("url") or ""), allow, headers=headers, timeout_s=max(int(config.get("timeout_ms") or 10000), 200) / 1000)

    async def _probe_ws(self, job: dict[str, Any], config: dict[str, Any], fields: list[dict[str, Any]], stages: Stages, mode: str, allow: list[AllowedEndpoint]) -> tuple[bool, dict[str, Any]]:
        url = str(config.get("url") or "")
        try:
            connector = await self._ws_connector(job, config, allow)
        except (ConnectorError, NetworkPolicyError) as exc:
            stages.set("REACH", "FAILED", str(exc))
            return False, {}
        try:
            await connector.start()
            try:
                await connector.wait_connected(connector.timeout_s + 1)
            except ConnectorError as exc:
                if exc.code == "AUTH":
                    stages.set("REACH", "PASSED", f"Reached {url}")
                    stages.set("AUTH", "FAILED", str(exc))
                else:
                    stages.set("REACH", "FAILED", str(exc))
                return False, {}
            stages.set("REACH", "PASSED", f"Connected to {url}")
            stages.set("AUTH", "NOT_APPLICABLE" if str(config.get("auth") or "none") == "none" else "PASSED", "")
            if mode == "CONNECTIVITY":
                return True, {}
            stages.set("SUBSCRIBE", "PASSED", "WebSocket open")
            frame = await connector.next_frame(0, SAMPLE_WAIT_S)
            if frame is None:
                stages.set("SAMPLE", "FAILED", f"No JSON frame within {SAMPLE_WAIT_S:.0f} s")
                return False, {}
            stages.set("SAMPLE", "PASSED", f"Received a {frame.size}-byte frame")
            if not fields:
                stages.set("MAP", "NOT_APPLICABLE", "No fields to map")
                return True, {}
            return _map_stage(stages, fields, project_json(fields, frame.document, frame.received_time))
        finally:
            await connector.close()

    # ------------------------------------------------------------------ capture

    async def _capture(self, job: dict[str, Any]) -> None:
        started = time.monotonic()
        try:
            samples, browse = await bounded(self._capture_inner(job), timeout=float(job.get("seconds") or 10) + 15)
        except Exception as exc:  # noqa: BLE001 - reported to the operator
            error = as_connector_error(exc) if not isinstance(exc, asyncio.TimeoutError) else ConnectorError("TIMEOUT", "Capture did not finish in time.")
            await self._report(
                job,
                {
                    "status": "FAILED",
                    "stages": [{"stage": "CAPTURE", "status": "FAILED", "duration_ms": int((time.monotonic() - started) * 1000), "detail": str(error)[:240]}],
                    "error_code": "CAPTURE_FAILED",
                    "diagnostic": str(error)[:240],
                    "samples": [],
                    "browse": [],
                },
            )
            return
        await self._report(
            job,
            {
                "status": "PASSED",
                "stages": [{"stage": "CAPTURE", "status": "PASSED", "duration_ms": int((time.monotonic() - started) * 1000), "detail": f"{len(samples)} sample group(s)"}],
                "samples": samples,
                "browse": browse,
                "diagnostic": "",
            },
        )

    async def _capture_inner(self, job: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        protocol = str(job.get("protocol") or "")
        config = job.get("config_json") or {}
        allow = self.allowlist_for(protocol, config)
        seconds = float(job.get("seconds") or 10)
        max_messages = int(job.get("max_messages") or 200)
        if protocol == "mqtt":
            topic = str(job.get("topic_filter") or config.get("topic_filter") or (config.get("topics") or ["#"])[0])
            connector = await self._mqtt_connector(job, config, allow, "fx-cap")
            try:
                messages = await mqtt_mod.capture(connector, topic, seconds, max_messages)
            finally:
                await connector.close()
            return group_samples(messages), []
        if protocol == "opcua":
            connector = await self._opc_connector(job, config, allow)
            try:
                return [], await connector.browse_children(str(job.get("browse_node") or "i=85"))
            finally:
                await connector.close()
        if protocol == "http":
            method = str(config.get("method") or "GET").upper()
            _check_http_approval(job, {method})
            connector = HttpPullConnector(
                str(config.get("base_url") or config.get("url") or ""),
                allow,
                timeout_s=max(int(config.get("timeout_ms") or 5000), 200) / 1000,
                query=config.get("query") or None,
                rate_limit_per_min=config.get("rate_limit_per_min"),
            )
            try:
                headers = await http_headers(config, job.get("secret_ref"), self.secret)
                path = str(job.get("path") or config.get("path") or "/")
                document, text = await connector.request_json_text(
                    method, path, headers, body=config.get("body") if method == "POST" else None, max_wait_s=8.0,
                )
            finally:
                await connector.close()
            return group_samples([(path, document, now_iso(), text)]), []
        if protocol == "websocket":
            connector = await self._ws_connector(job, config, allow)
            try:
                frames = await ws_mod.capture(connector, seconds, max(1, min(max_messages, 20)))
            finally:
                await connector.close()
            channel = urlparse(connector.url).path or "/"
            return group_samples([(channel, frame.document, frame.received_time, frame.raw) for frame in frames]), []
        raise ConnectorError("PROTOCOL", "Capture is not supported for this protocol.")


def auth_probe_path(test_path: Any, connection_path: Any) -> str:
    for candidate in (test_path, connection_path):
        text = str(candidate or "").strip()
        if text and text != "/":
            return text
    return ""


def auth_label(auth: str) -> str:
    return {"api_key": "API key", "bearer": "bearer token", "basic": "user name and password"}.get(auth, "credential")


def group_samples(messages: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    by_topic: dict[str, dict[str, Any]] = {}
    for item in messages:
        topic, payload, received = item[0], item[1], item[2]
        raw = item[3] if len(item) > 3 and item[3] else json.dumps(payload, ensure_ascii=False)
        truncated = len(raw.encode("utf-8")) > MAX_CAPTURE_BYTES
        body = {"truncated": True, "preview": raw[:500]} if truncated else payload
        fields = {"payload": body, "raw": raw[:500] if truncated else raw, "received_at": received, "truncated": truncated}
        entry = by_topic.get(topic)
        if entry is None:
            by_topic[topic] = {"topic": topic, **fields, "count": 1}
        else:
            entry["count"] += 1
            entry.update(fields)
    return list(by_topic.values())
