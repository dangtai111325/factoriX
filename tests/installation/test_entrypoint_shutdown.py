"""Isolated full-entrypoint process shutdown tests using controlled synthetic PATH fixtures.

These tests execute the exact shipped infrastructure/docker/entrypoint.sh via /bin/bash in
the isolated offline container where /opt/factorix is a read-only mount of the same commit.
They do NOT exercise Docker/tini, real PostgreSQL/RabbitMQ/TDengine, real workers, signals
to host services, or writer durability/fencing.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_ENTRYPOINT = REPO_ROOT / "infrastructure" / "docker" / "entrypoint.sh"
RUNTIME_ROOT = Path("/opt/factorix")
RUNTIME_ENTRYPOINT = RUNTIME_ROOT / "infrastructure" / "docker" / "entrypoint.sh"
WRAPPER_BIN = REPO_ROOT / "tests" / "installation" / "fixtures" / "entrypoint-bin"

pytestmark = pytest.mark.skipif(
    not (
        RUNTIME_ENTRYPOINT.is_file()
        and SOURCE_ENTRYPOINT.is_file()
        and RUNTIME_ENTRYPOINT.read_bytes() == SOURCE_ENTRYPOINT.read_bytes()
    ),
    reason="full entrypoint process fixture requires an isolated /opt/factorix read-only commit mount",
)


FAKE_PYTHON = r'''import os
import signal
import sys
import time
from pathlib import Path

args = sys.argv[1:]
markers = Path(os.environ["FX_TEST_MARKERS"])
log_path = Path(os.environ["FX_TEST_LOG"])


def unexpected(what):
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(what + "\n")
    sys.exit(42)


if args and args[0] == "-":
    code = sys.stdin.read()
    if "SELECT role FROM installation_profile" in code:
        print(os.environ.get("FX_TEST_ROLE", "CENTER"))
        sys.exit(0)
    if "for name in (\"FACTORIX_RABBITMQ_URL\"" in code:
        sys.exit(0)
    if "database_target(url)" in code:
        print("external factorix@postgres.invalid:5432/factorix")
        sys.exit(0)
    if "asyncpg.connect" in code or "validate_secret_inputs" in code or "resolve_database_url" in code:
        sys.exit(0)
    unexpected("unexpected stdin python snippet: " + code[:80].replace("\n", " "))
if args[:2] == ["-m", "factorix.platform.schema_guard"]:
    sys.exit(0)
if args[:2] == ["-m", "factorix.application.installation.tls_identity"]:
    sys.exit(0)
if args[:2] == ["-m", "factorix_acquisition"]:
    role = "acq"
elif args[:2] == ["-m", "factorix.ingestion"]:
    role = "ing"
elif args[:1] == ["/opt/factorix/infrastructure/docker/serve.py"]:
    role = "https" if "8443" in args else "http"
else:
    unexpected("unexpected python invocation: " + " ".join(args[:3]))

markers.mkdir(parents=True, exist_ok=True)
exit_code = int(os.environ.get("FX_TEST_EXIT_" + role.upper(), "0"))


def on_term(signum, frame):
    (markers / f"{role}.stopped").write_text(str(exit_code), encoding="ascii")
    sys.exit(exit_code)


signal.signal(signal.SIGTERM, on_term)
signal.signal(signal.SIGINT, on_term)
# Expose readiness only after the file is closed. The parent sends SIGTERM immediately.
ready = markers / f"{role}.ready"
pending = ready.with_suffix(".pending")
pending.write_text(str(os.getpid()), encoding="ascii")
pending.replace(ready)
if role == os.environ.get("FX_TEST_LISTENER") and os.environ.get("FX_TEST_HTTP_ABNORMAL_EXIT"):
    trigger = markers / f"{role}.trigger"
    deadline = time.monotonic() + 10.0
    while not trigger.exists():
        if time.monotonic() >= deadline:
            sys.exit(99)
        time.sleep(0.02)
    sys.exit(int(os.environ["FX_TEST_HTTP_ABNORMAL_EXIT"]))
while True:
    time.sleep(0.05)
'''


def _write_fake_python_stub(stub_path: Path) -> None:
    stub_path.write_text(FAKE_PYTHON, encoding="utf-8")


def _read_marker(markers: Path, name: str) -> str:
    return (markers / name).read_text(encoding="ascii").strip()


def _wait_ready(
    proc: subprocess.Popen[bytes], markers: Path, names: list[str], stderr_path: Path,
    timeout: float = 10.0, required_stderr: str | None = None,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.exists() else ""
        if all((markers / f"{name}.ready").is_file() for name in names) and (
            required_stderr is None or required_stderr in detail
        ):
            return
        if proc.poll() is not None:
            break
        time.sleep(0.02)
    missing = [name for name in names if not (markers / f"{name}.ready").is_file()]
    detail = stderr_path.read_text(encoding="utf-8", errors="replace")[-1500:] if stderr_path.exists() else ""
    raise AssertionError(f"entrypoint readiness missing {missing}; rc={proc.poll()}; stderr={detail}")


def _stop_owned_group(proc: subprocess.Popen[bytes]) -> None:
    """Cleanup only this test-created start_new_session process group."""
    if proc.poll() is None:
        try:
            if os.getpgid(proc.pid) == proc.pid:
                os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _start_entrypoint(
    tmp_path: Path, role: str, *, exits: dict[str, int] | None = None,
    http_abnormal: int | None = None, listener: str = "http",
) -> tuple[subprocess.Popen[bytes], Path, Path, Path]:
    markers = tmp_path / "markers"
    markers.mkdir()
    log_path = tmp_path / "unexpected.log"
    stub_path = tmp_path / "python_stub.py"
    _write_fake_python_stub(stub_path)
    env = {
        "PATH": f"{WRAPPER_BIN}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FX_TEST_PYTHON": sys.executable,
        "FX_TEST_PYTHON_STUB": str(stub_path),
        "FX_TEST_MARKERS": str(markers),
        "FX_TEST_LOG": str(log_path),
        "FX_TEST_ROLE": role,
        "FACTORIX_DATA_DIR": str(tmp_path / "data"),
        "FACTORIX_ACQUISITION_DIR": str(tmp_path / "acq"),
        "FACTORIX_STORAGE_EXPORT_DIR": str(tmp_path / "exports"),
        "FACTORIX_SECURITY_PROFILE": "legacy",
        "FACTORIX_SCHEMA_MODE": "verify",
        "FACTORIX_VERIFY_DB_WAIT_ATTEMPTS": "2",
    }
    for key, code in (exits or {}).items():
        env[f"FX_TEST_EXIT_{key.upper()}"] = str(code)
    if http_abnormal is not None:
        env["FX_TEST_HTTP_ABNORMAL_EXIT"] = str(http_abnormal)
        env["FX_TEST_LISTENER"] = listener
    stdout_path = tmp_path / "stdout.log"
    stderr_path = tmp_path / "stderr.log"
    with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
        proc = subprocess.Popen(
            ["/bin/bash", str(RUNTIME_ENTRYPOINT)],
            cwd=str(RUNTIME_ROOT),
            env=env,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
    return proc, markers, log_path, stderr_path


def _wait_exit(proc: subprocess.Popen[bytes], timeout: float = 12.0) -> int:
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AssertionError("entrypoint did not exit within deadline") from None


@pytest.mark.parametrize(
    ("exits", "expected_rc"),
    [({}, 0), ({"acq": 23, "ing": 0}, 23), ({"acq": 0, "ing": 29}, 29)],
    ids=["both-clean", "acq-fails", "ing-fails"],
)
def test_edge_shutdown_reports_writer_exit_status_and_reaps_all(
    tmp_path: Path, exits: dict[str, int], expected_rc: int,
) -> None:
    names = ["acq", "ing", "http", "https"]
    proc, markers, log_path, stderr_path = _start_entrypoint(tmp_path, "EDGE", exits=exits)
    try:
        _wait_ready(proc, markers, names, stderr_path)
        os.kill(proc.pid, signal.SIGTERM)
        rc = _wait_exit(proc)
        assert rc == expected_rc
        for name in names:
            assert (markers / f"{name}.stopped").is_file(), f"{name} was not stopped"
        assert _read_marker(markers, "acq.stopped") == str(exits.get("acq", 0))
        assert _read_marker(markers, "ing.stopped") == str(exits.get("ing", 0))
        assert _read_marker(markers, "http.stopped") == "0"
        assert _read_marker(markers, "https.stopped") == "0"
        assert not log_path.exists(), log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    finally:
        _stop_owned_group(proc)


def test_center_has_no_local_workers_and_clean_shutdown_returns_zero(tmp_path: Path) -> None:
    proc, markers, log_path, stderr_path = _start_entrypoint(tmp_path, "CENTER")
    try:
        _wait_ready(
            proc, markers, ["http", "https"], stderr_path,
            required_stderr="Installation role is CENTER; local OT acquisition/ingestion workers stay disabled.",
        )
        os.kill(proc.pid, signal.SIGTERM)
        rc = _wait_exit(proc)
        assert rc == 0, stderr_path.read_text(encoding="utf-8", errors="replace")[-1500:]
        assert _read_marker(markers, "http.stopped") == "0"
        assert _read_marker(markers, "https.stopped") == "0"
        assert not (markers / "acq.ready").exists() and not (markers / "ing.ready").exists()
        assert not log_path.exists(), log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    finally:
        _stop_owned_group(proc)


def test_http_abnormal_exit_propagates_original_code_and_stops_remaining_children(tmp_path: Path) -> None:
    names = ["acq", "ing", "http", "https"]
    proc, markers, log_path, stderr_path = _start_entrypoint(tmp_path, "EDGE", http_abnormal=17)
    try:
        _wait_ready(proc, markers, names, stderr_path)
        (markers / "http.trigger").write_text("go", encoding="ascii")
        rc = _wait_exit(proc)
        assert rc == 17
        for name in ("acq", "ing", "https"):
            assert (markers / f"{name}.stopped").is_file(), f"{name} was left running after HTTP failure"
            assert _read_marker(markers, f"{name}.stopped") == "0"
        assert not log_path.exists(), log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    finally:
        _stop_owned_group(proc)

@pytest.mark.parametrize("code,expected", [(19, 19), (0, 1)])
def test_losing_https_fails_closed_and_reaps_all_siblings(tmp_path: Path, code: int, expected: int) -> None:
    names = ["acq", "ing", "http", "https"]
    proc, markers, log_path, stderr_path = _start_entrypoint(tmp_path, "EDGE", http_abnormal=code, listener="https")
    try:
        _wait_ready(proc, markers, names, stderr_path)
        (markers / "https.trigger").write_text("go", encoding="ascii")
        assert _wait_exit(proc) == expected
        for name in ("acq", "ing", "http"):
            assert _read_marker(markers, f"{name}.stopped") == "0"
        assert not log_path.exists()
    finally:
        _stop_owned_group(proc)
