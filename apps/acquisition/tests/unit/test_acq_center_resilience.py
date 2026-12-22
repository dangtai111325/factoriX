"""PostgreSQL control-plane & secret-store resilience in factorix_acquisition:

* connection secret fetch retries transient failures with backoff;
* a cached secret survives a config revision and is used when re-read fails;
* CENTER failure is reported on the connection only after grace;
* OPC UA watchdog and poll budget tolerate one slow probe / reconnect.
"""

from __future__ import annotations

import hashlib
import os
from typing import Any

import pytest

from factorix.domain.network import parse_allowlist
from factorix.platform.security import encrypt_secret
from factorix_acquisition import config_provider as cp_mod
from factorix_acquisition.config_provider import PgSecretStore
from factorix_acquisition.connectors.errors import ConnectorError
from factorix_acquisition.connectors.opcua import OpcUaConnector
from factorix_acquisition.jobs import CENTER_FAILURE_GRACE, JobRunner, build_specs, read_budget_s

DATA_KEY = os.environ["FACTORIX_DATA_KEY"]


class SecretBackend:
    def __init__(self, outcomes: list[Any], *, secret_text: str = "value-1") -> None:
        self.outcomes = list(outcomes)
        self.secret_text = secret_text
        self.calls = 0

    async def fetch(self, ref: str) -> tuple[bytes, str] | None:
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == "MISSING":
            return None
        cipher = encrypt_secret(DATA_KEY, self.secret_text)
        return cipher, hashlib.sha256(cipher).hexdigest()


@pytest.mark.asyncio
async def test_secret_retries_until_pg_answers() -> None:
    backend = SecretBackend([ConnectionError("transient"), TimeoutError("slow")])
    store = PgSecretStore(DATA_KEY, fetcher=backend.fetch, retry_delays_s=(0.0, 0.0, 0.0))
    assert await store.get("ref-1") == "value-1"
    assert await store.get("ref-1") == "value-1"  # cached
    assert backend.calls == 3


@pytest.mark.asyncio
async def test_secret_gives_up_with_center_error_when_nothing_is_cached() -> None:
    backend = SecretBackend([ConnectionError("down")] * 10)
    store = PgSecretStore(DATA_KEY, fetcher=backend.fetch, retry_delays_s=(0.0, 0.0, 0.0))
    with pytest.raises(ConnectorError) as info:
        await store.get("ref-1")
    assert info.value.code == "CENTER"
    assert backend.calls == 1 + 3


@pytest.mark.asyncio
async def test_secret_not_found_is_auth_without_retry() -> None:
    backend = SecretBackend(["MISSING"])
    store = PgSecretStore(DATA_KEY, fetcher=backend.fetch, retry_delays_s=(0.0, 0.0, 0.0))
    with pytest.raises(ConnectorError) as info:
        await store.get("ref-1")
    assert info.value.code == "AUTH"
    assert backend.calls == 1


@pytest.mark.asyncio
async def test_cached_secret_survives_new_revision_when_pg_is_unavailable() -> None:
    backend = SecretBackend([])
    store = PgSecretStore(DATA_KEY, fetcher=backend.fetch, retry_delays_s=(0.0, 0.0, 0.0))
    assert await store.get("ref-1") == "value-1"
    assert await store.get("gone") == "value-1"

    store.reconcile({"ref-1"})
    assert store.cached_value("gone") is None
    backend.outcomes = [TimeoutError("slow")] * 10
    assert await store.get("ref-1") == "value-1"
    calls = backend.calls
    assert await store.get("ref-1") == "value-1"
    assert backend.calls == calls


class _Host:
    def __init__(self, min_degrade_s: float = 0.0) -> None:
        self.failures: list[ConnectorError] = []
        self.emitted: list[Any] = []
        # 0 disables the BAD-sample hysteresis so state and BAD rows are observable at once.
        self.min_degrade_s = min_degrade_s

    async def connector(self, spec):  # noqa: ANN001
        raise AssertionError

    async def secret(self, secret_ref: str) -> str:
        return ""

    async def emit(self, spec, samples) -> int:  # noqa: ANN001
        self.emitted.extend(samples)
        return len(samples)

    def record_ok(self, connection_id, read_ms, samples, at=None, *, job_id=None) -> None:  # noqa: ANN001
        return None

    def record_failure(self, connection_id, error, *, job_id=None) -> None:  # noqa: ANN001
        self.failures.append(error)


def _spec(protocol: str = "http", config: dict[str, Any] | None = None):  # noqa: ANN202
    snapshot = {
        "connections": [{"id": "c1", "protocol": protocol, "status": "ACTIVE", "config_json": config or {}, "secret_ref": None}],
        "jobs": [{"id": "j1", "connection_id": "c1", "enabled": True, "mode": "POLL", "interval_ms": 1000}],
        "source_fields": [{"id": "f1", "acquisition_job_id": "j1", "address_json": {"path": "/x"}, "native_datatype": "float64", "decode_json": {}}],
        "signal_bindings": [{"source_field_id": "f1", "signal_id": "s1", "resource_id": "r1", "data_type": "float64"}],
    }
    return build_specs(snapshot)["j1"]


@pytest.mark.asyncio
async def test_center_failure_is_reported_only_after_the_grace() -> None:
    host = _Host()
    runner = JobRunner(_spec(), host)
    error = ConnectorError("CENTER", "Cannot fetch the connection secret from PostgreSQL.")
    for _ in range(CENTER_FAILURE_GRACE - 1):
        await runner._failed(error)
    assert host.failures == [] and host.emitted == []
    await runner._failed(error)
    assert [e.code for e in host.failures] == ["CENTER"]
    assert len(host.emitted) == 1 and host.emitted[0].quality == "BAD"


@pytest.mark.asyncio
async def test_device_failure_is_reported_at_once() -> None:
    host = _Host()
    runner = JobRunner(_spec(), host)
    await runner._failed(ConnectorError("TIMEOUT", "late"))
    assert [e.code for e in host.failures] == ["TIMEOUT"] and len(host.emitted) == 1


@pytest.mark.asyncio
async def test_transient_failure_does_not_blank_values_with_bad_samples() -> None:
    """WS-Q: with the default 10 s hysteresis one failed read records the error but emits no BAD rows."""
    host = _Host(min_degrade_s=10.0)
    runner = JobRunner(_spec(), host)
    runner._mark_ok()
    await runner._failed(ConnectorError("TIMEOUT", "late"))
    assert [e.code for e in host.failures] == ["TIMEOUT"]
    assert host.emitted == []
    # Sustained: no success for the whole window -> BAD once, not on every retry.
    runner._last_ok_mono = runner._last_ok_mono - 11.0  # type: ignore[operator]
    await runner._failed(ConnectorError("TIMEOUT", "late"))
    await runner._failed(ConnectorError("TIMEOUT", "late"))
    assert len(host.emitted) == 1 and host.emitted[0].quality == "BAD"
    await runner._failed(ConnectorError("TIMEOUT", "late"))
    assert len(host.emitted) == 1


def test_opcua_watchdog_tolerates_a_slow_probe() -> None:
    allow = parse_allowlist(["10.0.0.5:4840"])
    endpoint = "opc.tcp://10.0.0.5:4840/sim/"
    assert OpcUaConnector(endpoint, allow, timeout_s=4.0).watchdog_s == 5.0
    assert OpcUaConnector(endpoint, allow, timeout_s=8.0).watchdog_s == 8.0
    assert OpcUaConnector(endpoint, allow, timeout_s=4.0, watchdog_s=1.0).watchdog_s == 1.0


def test_opcua_poll_budget_covers_a_reconnect() -> None:
    budget = read_budget_s(_spec("opcua", {"endpoint": "opc.tcp://10.0.0.5:4840/sim/", "timeout_ms": 4000}))
    assert budget >= 4.0 * 3 + 4.0
    assert budget <= 45.0
    assert cp_mod.SECRET_RETRY_DELAYS_S == (0.25, 0.5, 1.0)


@pytest.mark.asyncio
async def test_slow_poll_reports_stage_durations_without_job_config(monkeypatch, caplog) -> None:
    from types import SimpleNamespace

    import factorix_acquisition.jobs as jobs

    host = _Host()
    runner = JobRunner(_spec("opcua", {"url": "private-endpoint"}), host)
    clock = 100.0

    async def read():
        nonlocal clock
        clock += 3.5
        return []

    async def emit(spec, samples):
        nonlocal clock
        clock += 0.5
        return 0

    async def stop(delay):
        assert delay == 0
        raise jobs.asyncio.CancelledError

    monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(jobs, "asyncio", SimpleNamespace(sleep=stop, CancelledError=jobs.asyncio.CancelledError))
    monkeypatch.setattr(runner, "read_once", read)
    monkeypatch.setattr(host, "emit", emit)
    with pytest.raises(jobs.asyncio.CancelledError):
        await runner._run_poll()
    assert "protocol=opcua" in caplog.text
    assert "lag_ms=0 read_ms=3500 emit_ms=500" in caplog.text
    assert "private-endpoint" not in caplog.text
    assert runner.stats.reads == 1


def test_slow_poll_logging_is_bounded_per_job(caplog) -> None:
    runner = JobRunner(_spec(), _Host())
    runner._report_overrun(0, 0, 0.5, 0.75)
    assert not caplog.records
    runner._report_overrun(1, 3, 3.5, 3.75)
    runner._report_overrun(4, 4, 5.5, 6)
    assert len(caplog.records) == 1
    assert "lag_ms=2000 read_ms=500 emit_ms=250" in caplog.text
    runner._report_overrun(64, 64, 64.5, 66)
    assert len(caplog.records) == 2
    assert "lag_ms=0 read_ms=500 emit_ms=1500" in caplog.text
