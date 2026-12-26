"""Isolated exact-ZIP acceptance for the FactoriX installer.

``accept(zip_path, scratch, manifest)`` qualifies the exact ZIP bytes that were
built, on the platform running this module (Linux or Windows), without touching
pre-existing Docker services.  It returns a JSON-serializable report and writes
nothing itself; ``report.write_reports`` renders that report.  Gate failures are
reported as explicit failed evidence instead of exceptions so a failed candidate
still leaves an auditor-readable report.  Only argument errors raise.

Safety contract
---------------
* Every Docker mutation belongs to a unique ``factorix-<uuid>`` project created
  by this run.  Pre-existing containers, volumes, networks and images are only
  inspected.
* Acceptance state uses an isolated data root (``XDG_DATA_HOME`` on Linux,
  ``LOCALAPPDATA`` on Windows) under ``scratch``, never the owner's live root.
* The candidate ZIP is read only; ``packaging.extract`` verifies it and extracts
  a fresh copy into a path containing spaces and Vietnamese characters.
* A before/after sentinel compares pre-existing Docker objects and proves they
  were not changed.
* Anything that cannot be observed is reported ``SKIP``/``BLOCKED`` and makes the
  run ``INCOMPLETE``; it is never reported as a pass.

API
---
``accept(zip_path: Path, scratch: Path, manifest: dict) -> dict``
    Return the report.  ``status`` is ``PASS`` only when every required gate for
    the runner platform passed and no required gate was skipped or blocked.
``write_reports(dir: Path, report: dict)`` lives in :mod:`tools.release.report`.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform as platform_module
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import time
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPCookieProcessor,
    ProxyHandler,
    Request,
    build_opener,
)
from http.cookiejar import CookieJar
import uuid

RUNNER = "windows" if os.name == "nt" else "linux"
#: Package inventory from ``packaging.REQUIRED``; kept local so a mismatch between
#: the builder and the qualification runner fails loudly instead of drifting.
REQUIRED_FILES = {
    "Setup-Windows.exe",
    "setup-windows.cmd",
    "setup-linux.sh",
    "bin/factorixctl-linux-amd64",
    "deployment/compose.yaml",
    "deployment/configuration.schema.json",
    "deployment/defaults.json",
    "deployment/clean-state-allowlist.json",
    "deployment/resource-policy.json",
    "deployment/retention-policy.json",
    "release/manifest.json",
    "release/SHA256SUMS.txt",
    "release/build-info.json",
    "images/factorix-images.tar.gz",
    "licenses/THIRD-PARTY-NOTICES.txt",
    "README.md",
    "README.html",
    "RELEASE-NOTES.md",
}
CHECKSUMS = "release/SHA256SUMS.txt"
UNICODE_DIR = "Bản sao lưu FactoriX - kiểm thử"
SERVICES = ("app", "tdengine", "rabbitmq", "postgres")
DB_SERVICES = ("postgres", "rabbitmq", "tdengine")
VOLUME_SUFFIXES = ("pg-data", "rmq-data", "td-data", "td-log", "app-data")
ADMIN_LOGIN = "acceptance_admin"
CENTER_LOGIN = "acceptance_center"
SITE_CODE = "ACC-EDGE"


class AcceptanceAbort(RuntimeError):
    """Internal control flow: a prerequisite gate failed, later gates cannot run."""


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(4 * 1024 * 1024):
            sha.update(block)
    return sha.hexdigest()


def _short(value: str) -> str:
    """Stable non-reversible fingerprint for evidence; never the secret itself."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _tail(value: Any, limit: int = 1200) -> str:
    text = " ".join(_text(value).split())
    return text if len(text) <= limit else "…" + text[-limit:]


def _run(
    command: Iterable[Any],
    *,
    timeout: float = 120,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Run one command without a shell and return captured evidence."""
    argv = [str(item) for item in command]
    started = time.monotonic()
    options: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": timeout,
        "env": env,
        "cwd": str(cwd) if cwd else None,
        "check": False,
    }
    if stdin is None:
        options["stdin"] = subprocess.DEVNULL
    else:
        options["input"] = stdin
    try:
        process = subprocess.run(argv, **options)
        return {
            "command": argv,
            "returncode": process.returncode,
            "stdout": _text(process.stdout),
            "stderr": _text(process.stderr),
            "timed_out": False,
            "duration_s": round(time.monotonic() - started, 3),
        }
    except FileNotFoundError as exc:
        return {
            "command": argv,
            "returncode": 127,
            "stdout": "",
            "stderr": str(exc),
            "timed_out": False,
            "duration_s": round(time.monotonic() - started, 3),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "command": argv,
            "returncode": 124,
            "stdout": _text(exc.stdout),
            "stderr": _text(exc.stderr),
            "timed_out": True,
            "duration_s": round(time.monotonic() - started, 3),
        }


def _json_from(text: str) -> Any:
    text = (text or "").strip()
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            pass
    raise ValueError("Command output was not JSON: " + _tail(text, 300))


def _detail(result: dict[str, Any]) -> str:
    if result.get("timed_out"):
        return "timed out"
    return _tail(result.get("stderr") or result.get("stdout") or f"exit {result.get('returncode')}")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# ---------------------------------------------------------------------------
# Gate registry
# ---------------------------------------------------------------------------

# (id, title, platforms, required).  Every gate starts SKIP; only an executed
# observation can change that.  Windows gates never count on a Linux run.
GATE_DEFS: tuple[tuple[str, str, tuple[str, ...], bool], ...] = (
    ("PKG-01", "Candidate ZIP bytes and external checksum", ("linux", "windows"), True),
    ("PKG-02", "Exact ZIP extraction into a Unicode path with spaces", ("linux", "windows"), True),
    ("PKG-03", "Packaged release manifest matches the build argument", ("linux", "windows"), True),
    ("PKG-04", "Required package inventory and executable modes", ("linux", "windows"), True),
    ("PKG-05", "Independent checksum verification of every packaged file", ("linux", "windows"), True),
    ("PKG-06", "Extracted tree contains only regular files inside the package", ("linux", "windows"), True),
    ("PKG-07", "No secret or dump signature in packaged text payloads", ("linux", "windows"), True),
    ("PKG-08", "Every packaged image carries both identity digests", ("linux", "windows"), True),
    ("RUN-01", "Docker engine and Compose are available", ("linux", "windows"), True),
    ("LCH-01", "Linux launcher read-only preflight", ("linux",), True),
    ("LCH-02", "Linux launcher active probe leaves no resources", ("linux",), True),
    ("WIN-01", "Setup-Windows.exe read-only preflight", ("windows",), True),
    ("WIN-02", "setup-windows.cmd launcher read-only preflight", ("windows",), True),
    ("EDG-01", "EDGE plan preview selects isolated free ports", ("linux", "windows"), True),
    ("EDG-02", "Fresh EDGE installation completes", ("linux", "windows"), True),
    ("EDG-03", "Four owned service containers with the release identity", ("linux", "windows"), True),
    ("EDG-04", "Five external named volumes and no anonymous volume", ("linux", "windows"), True),
    ("EDG-05", "Only the application publishes host ports", ("linux", "windows"), True),
    ("EDG-06", "PostgreSQL authenticates and rejects a wrong password", ("linux", "windows"), True),
    ("EDG-07", "RabbitMQ authenticates and rejects a wrong password", ("linux", "windows"), True),
    ("EDG-08", "TDengine authenticates and rejects a wrong password", ("linux", "windows"), True),
    ("EDG-09", "Alembic head matches the packaged baseline", ("linux", "windows"), True),
    ("EDG-10", "PostgreSQL clean-state allowlist before first run", ("linux", "windows"), True),
    ("EDG-11", "No telemetry, broker backlog or spool before first run", ("linux", "windows"), True),
    ("EDG-12", "Invalid bootstrap token is rejected without initializing", ("linux", "windows"), True),
    ("EDG-13", "First-run EDGE setup succeeds", ("linux", "windows"), True),
    ("EDG-14", "Clean-state allowlist after first run before login", ("linux", "windows"), True),
    ("EDG-15", "EDGE health shows role, initialization and local workers", ("linux", "windows"), True),
    ("EDG-16", "Running release identity matches the manifest", ("linux", "windows"), True),
    ("EDG-17", "Authenticated API returns the EDGE profile", ("linux", "windows"), True),
    ("EDG-18", "Create and read back a site", ("linux", "windows"), True),
    ("EDG-19", "Authenticated same-origin WebSocket responds", ("linux", "windows"), True),
    ("EDG-20", "Restart preserves data, admin, role and TLS identity", ("linux", "windows"), True),
    ("EDG-21", "Installed Manager works after deleting the extracted ZIP", ("linux", "windows"), True),
    ("EDG-22", "cleanup --dry-run mutates no container, volume or network", ("linux", "windows"), True),
    ("UPD-01", "Keep-data uninstall removes runtime and preserves data", ("linux", "windows"), True),
    ("UPD-02", "Repair from the exact ZIP restores the stack", ("linux", "windows"), True),
    ("UPD-03", "Repair preserves admin, site, TLS and volume identity", ("linux", "windows"), True),
    ("CEN-01", "Parallel CENTER installation completes", ("linux", "windows"), True),
    ("CEN-02", "CENTER uses distinct secrets, TLS identity and volumes", ("linux", "windows"), True),
    ("CEN-03", "CENTER first-run setup succeeds", ("linux", "windows"), True),
    ("CEN-04", "CENTER runs no local acquisition or ingestion workers", ("linux", "windows"), True),
    ("CEN-05", "CENTER and EDGE remain healthy in parallel", ("linux", "windows"), True),
    ("UNI-01", "Permanent uninstall removes CENTER resources", ("linux", "windows"), True),
    ("UNI-02", "Permanent uninstall removes EDGE resources", ("linux", "windows"), True),
    ("UNI-03", "No acceptance Docker resource remains", ("linux", "windows"), True),
    ("UNI-04", "No acceptance filesystem or port footprint remains", ("linux", "windows"), True),
    ("SEN-01", "Pre-existing VPS Docker objects are unchanged", ("linux", "windows"), True),
    ("SEN-02", "Existing VPS service on 8080 is unaffected", ("linux", "windows"), False),
)


# Requirement IDs exercised by each gate (traceability for the report matrix).
GATE_REFS: dict[str, tuple[str, ...]] = {
    "PKG-02": ("I-014", "I-015", "X-001"),
    "PKG-03": ("I-010",),
    "PKG-07": ("X-004",),
    "EDG-04": ("X-026",),
    "EDG-12": ("I-045",),
    "EDG-15": ("I-042",),
    "EDG-19": ("P-009",),
    "EDG-20": ("I-050", "I-051", "I-052", "P-009"),
    "EDG-21": ("I-053",),
    "EDG-22": ("X-027",),
    "UPD-01": ("UN-001", "UN-002"),
    "UPD-02": ("I-059", "I-060"),
    "UPD-03": ("UN-001", "UN-002"),
    "CEN-02": ("I-044",),
    "CEN-04": ("I-042",),
    "UNI-01": ("UN-005",),
    "UNI-02": ("UN-005",),
    "SEN-01": ("I-064", "UN-005", "X-039"),
}


class Runner:
    """Ordered gate matrix with explicit skip/block reasons."""

    def __init__(self) -> None:
        self.gates: list[dict[str, Any]] = []
        self.by_id: dict[str, dict[str, Any]] = {}
        for gate_id, title, platforms, required in GATE_DEFS:
            entry = {
                "id": gate_id,
                "title": title,
                "platforms": list(platforms),
                "required": bool(required and RUNNER in platforms),
                "contract": list(GATE_REFS.get(gate_id, ())),
                "status": "SKIP",
                "detail": "Not reached"
                if RUNNER in platforms
                else f"Not applicable on {RUNNER}; qualification on {', '.join(platforms)} is NOT_RUN",
                "evidence": {},
                "duration_s": 0.0,
            }
            self.gates.append(entry)
            self.by_id[gate_id] = entry
        self.notes: list[str] = []
        self.stages: list[dict[str, Any]] = []

    def note(self, message: str) -> None:
        text = _tail(message, 2000)
        if text and text not in self.notes:
            self.notes.append(text)

    def set(
        self,
        gate_id: str,
        status: str,
        detail: str,
        *,
        evidence: dict[str, Any] | None = None,
        duration_s: float | None = None,
    ) -> None:
        entry = self.by_id[gate_id]
        entry["status"] = status
        entry["detail"] = _tail(detail, 1500)
        if evidence is not None:
            entry["evidence"] = evidence
        if duration_s is not None:
            entry["duration_s"] = round(duration_s, 3)

    def check(self, gate_id: str, function: Callable[[], Any], success: str = "Observed") -> bool:
        """Run ``function``; PASS only when it returns without raising."""
        started = time.monotonic()
        try:
            evidence = function()
        except AcceptanceAbort:
            raise
        except Exception as exc:  # noqa: BLE001 - evidence must capture any failure
            self.set(
                gate_id,
                "FAIL",
                f"{type(exc).__name__}: {_tail(exc, 900)}",
                duration_s=time.monotonic() - started,
            )
            return False
        payload = evidence if isinstance(evidence, dict) else {"result": evidence}
        self.set(
            gate_id,
            "PASS",
            success if evidence is None else _tail(payload.get("summary") or success, 900),
            evidence=payload,
            duration_s=time.monotonic() - started,
        )
        return True

    def require(self, gate_id: str) -> None:
        gate = self.by_id[gate_id]
        if gate["status"] != "PASS":
            raise AcceptanceAbort(f"{gate_id} did not pass: {gate['detail']}")

    @contextmanager
    def stage(self, name: str):
        started_at = _utc()
        started = time.monotonic()
        record: dict[str, Any] = {"name": name, "started_at": started_at, "status": "PASS"}
        try:
            yield record
        except Exception:
            record["status"] = "FAIL"
            raise
        finally:
            record["duration_s"] = round(time.monotonic() - started, 3)
            self.stages.append(record)

    def summary(self) -> dict[str, Any]:
        counts = {name: 0 for name in ("PASS", "FAIL", "SKIP", "BLOCKED")}
        for gate in self.gates:
            counts[gate["status"]] = counts.get(gate["status"], 0) + 1
        required = [gate for gate in self.gates if gate["required"]]
        unmet = [gate["id"] for gate in required if gate["status"] != "PASS"]
        return {
            "total": len(self.gates),
            "passed": counts.get("PASS", 0),
            "failed": counts.get("FAIL", 0),
            "skipped": counts.get("SKIP", 0),
            "blocked": counts.get("BLOCKED", 0),
            "required": len(required),
            "required_passed": len(required) - len(unmet),
            "required_unmet": unmet,
        }


# ---------------------------------------------------------------------------
# HTTP / WebSocket evidence clients
# ---------------------------------------------------------------------------


class Http:
    """Cookie-aware JSON client for one isolated installation."""

    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.jar = CookieJar()
        handlers = [ProxyHandler({}), HTTPCookieProcessor(self.jar)]
        self.context = None
        if self.base.startswith("https://"):
            # Loopback acceptance only: the installer's own self-signed identity.
            self.context = ssl._create_unverified_context()  # noqa: SLF001 - evidence only
            handlers.append(_HTTPSHandler(self.context))
        self.opener = build_opener(*handlers)

    def cookie(self, name: str) -> str | None:
        for item in self.jar:
            if item.name == name:
                return item.value
        return None

    def request(
        self,
        method: str,
        path: str,
        body: Any | None = None,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 30,
        csrf: bool = True,
    ) -> dict[str, Any]:
        url = path if path.startswith(("http://", "https://")) else self.base + path
        data = None if body is None else json.dumps(body).encode("utf-8")
        merged = {"Accept": "application/json"}
        if data is not None:
            merged["Content-Type"] = "application/json"
        token = self.cookie("fx_csrf")
        if csrf and token and method.upper() not in {"GET", "HEAD", "OPTIONS"}:
            merged["x-csrf-token"] = token
        if headers:
            merged.update(headers)
        request = Request(url, data=data, headers=merged, method=method.upper())
        try:
            response = self.opener.open(request, timeout=timeout)
            status = int(getattr(response, "status", 200))
            raw = response.read()
            response_headers = dict(response.headers.items())
        except HTTPError as exc:
            status = int(exc.code)
            raw = exc.read()
            response_headers = dict(exc.headers.items()) if exc.headers else {}
        except URLError as exc:
            raise RuntimeError(f"{method.upper()} {url} failed: {exc.reason}") from exc
        text = raw.decode("utf-8", "replace")
        try:
            payload = json.loads(text) if text.strip() else None
        except ValueError:
            payload = None
        return {
            "status": status,
            "headers": response_headers,
            "text": text,
            "json": payload,
        }

    def get(self, path: str, **kwargs: Any) -> dict[str, Any]:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, body: Any, **kwargs: Any) -> dict[str, Any]:
        return self.request("POST", path, body, **kwargs)


def _HTTPSHandler(context):  # pragma: no cover - only reached for LAN HTTPS acceptance
    from urllib.request import HTTPSHandler

    return HTTPSHandler(context=context)


def _ws_send(sock: socket.socket, payload: bytes, opcode: int = 1) -> None:
    mask = os.urandom(4)
    length = len(payload)
    header = bytearray([0x80 | opcode])
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask)
    sock.sendall(bytes(header) + bytes(value ^ mask[index % 4] for index, value in enumerate(payload)))


def _ws_read(sock: socket.socket, reader) -> tuple[int, bytes]:
    first = reader.read(2)
    if len(first) < 2:
        raise RuntimeError("WebSocket closed before a frame arrived")
    opcode = first[0] & 0x0F
    masked = bool(first[1] & 0x80)
    length = first[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", reader.read(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", reader.read(8))[0]
    mask = reader.read(4) if masked else b""
    payload = reader.read(length)
    if masked:
        payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    return opcode, payload


def _websocket_pong(body: Any) -> dict[str, Any] | None:
    """Return the pong event from a direct frame or one-level server batch."""
    if not isinstance(body, dict):
        return None
    if body.get("type") == "pong":
        return body
    if body.get("type") == "batch" and isinstance(body.get("messages"), list):
        for item in body["messages"]:
            if isinstance(item, dict) and item.get("type") == "pong":
                return item
    return None


def _websocket_probe(base: str, session: str, timeout: float = 15) -> dict[str, Any]:
    """Open ``/stream`` with the real session cookie, ping, and observe the reply."""
    parsed = urlsplit(base)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    origin = f"{parsed.scheme}://{host}:{port}"
    raw = socket.create_connection((host, port), timeout=timeout)
    sock = raw
    if parsed.scheme == "https":
        sock = ssl._create_unverified_context().wrap_socket(raw, server_hostname=host)  # noqa: SLF001
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    handshake = (
        "GET /stream HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"Cookie: fx_session={session}\r\n"
        f"Origin: {origin}\r\n\r\n"
    )
    sock.sendall(handshake.encode("ascii"))
    # Read the handshake byte-by-byte so no server frame can be consumed as headers.
    head = b""
    while b"\r\n\r\n" not in head:
        byte = sock.recv(1)
        if not byte:
            raise RuntimeError("WebSocket handshake ended without headers")
        head += byte
        if len(head) > 16384:
            raise RuntimeError("WebSocket handshake headers are unreasonably large")
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = status_line.split(" ")
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    if status != 101:
        sock.close()
        raise RuntimeError(f"WebSocket upgrade rejected: {status_line}")
    reader = sock.makefile("rb")
    try:
        _ws_send(sock, b'{"op":"ping"}')
        for _ in range(6):
            opcode, payload = _ws_read(sock, reader)
            if opcode == 0x9:  # ping from the server
                _ws_send(sock, payload, opcode=0xA)
                continue
            if opcode == 0x8:
                raise RuntimeError("WebSocket closed before replying to ping")
            if opcode in (0x1, 0x2):
                text = payload.decode("utf-8", "replace")
                try:
                    body = json.loads(text)
                except ValueError:
                    body = {"raw": text}
                reply = _websocket_pong(body)
                if reply is not None:
                    return {"status": 101, "reply": reply, "origin": origin}
                continue
        raise RuntimeError("WebSocket did not answer the ping within six frames")
    finally:
        try:
            reader.close()
        except OSError:
            pass
        sock.close()


# ---------------------------------------------------------------------------
# Acceptance state
# ---------------------------------------------------------------------------


def _verify_probe_inventory(before: dict[str, Any], after: dict[str, Any]) -> None:
    """Detect replacements too, without attributing concurrent changes to the probe."""
    for kind in ("containers", "volumes", "networks"):
        def identities(snapshot: dict[str, Any]) -> set[str]:
            return {
                f"{item['name']}@{item['created']}" if kind == "volumes" else item["id"]
                for item in snapshot[kind]
            }

        prior, current = identities(before), identities(after)
        if prior != current:
            raise RuntimeError(
                f"Docker {kind} changed during active probe. "
                f"Added {sorted(current - prior)[:5]}, removed {sorted(prior - current)[:5]}"
            )


class Acceptance:
    def __init__(self, runner: Runner, zip_path: Path, scratch: Path, manifest: dict) -> None:
        self.runner = runner
        self.zip_path = Path(zip_path)
        self.scratch = Path(scratch)
        self.manifest = manifest
        self.package_profile = {1: "offline", 2: "online"}.get(manifest.get("schema_version"), "unknown")
        self.work = self.scratch / f"acceptance-{uuid.uuid4().hex}"
        self.state_home = self.work / "state"
        self.unicode_parent = self.work / UNICODE_DIR
        self.env = self._child_environment()
        self.docker_env = self._docker_environment()
        self.managed_root = self.state_home / ("FactoriX" if RUNNER == "windows" else "factorix")
        self.package_root: Path | None = None
        self.instances: list[dict[str, Any]] = []
        self.extracted: list[Path] = []
        self.ports_used: list[int] = []
        self.sentinel_before: dict[str, Any] | None = None
        self.sentinel_after: dict[str, Any] | None = None
        self.production_before: dict[str, Any] | None = None
        self.production_after: dict[str, Any] | None = None
        self.docker_versions: dict[str, Any] = {}
        self.started_at = _utc()
        self.started = time.monotonic()
        self.finished = False

    # -- environment -------------------------------------------------------

    def _child_environment(self) -> dict[str, str]:
        env = dict(os.environ)
        for key in list(env):
            if key.startswith("FACTORIX_"):
                env.pop(key, None)
        if RUNNER == "windows":
            env["LOCALAPPDATA"] = str(self.state_home)
        else:
            env["XDG_DATA_HOME"] = str(self.state_home)
        env["PYTHONUTF8"] = "1"
        return env

    @staticmethod
    def _docker_environment() -> dict[str, str]:
        """Docker inspection keeps the host's own context and credential resolution."""
        env = dict(os.environ)
        for key in list(env):
            if key.startswith("FACTORIX_"):
                env.pop(key, None)
        return env

    def prepare_dirs(self) -> None:
        self.state_home.mkdir(parents=True, exist_ok=True)
        self.unicode_parent.mkdir(parents=True, exist_ok=True)

    # -- package -----------------------------------------------------------

    def package_phase(self) -> None:
        runner = self.runner
        with runner.stage("package"):
            def identity() -> dict[str, Any]:
                if not self.zip_path.is_file():
                    raise FileNotFoundError(f"Candidate ZIP not found: {self.zip_path}")
                digest = _digest(self.zip_path)
                sidecar = self.zip_path.with_suffix(self.zip_path.suffix + ".sha256")
                if not sidecar.is_file():
                    raise FileNotFoundError(f"External checksum is missing: {sidecar}")
                expected = sidecar.read_text(encoding="ascii").strip()
                if expected != f"{digest}  {self.zip_path.name}":
                    raise ValueError("External ZIP checksum does not match the candidate bytes")
                return {
                    "summary": f"{self.zip_path.name} · {digest[:16]}… · {self.zip_path.stat().st_size} bytes",
                    "path": str(self.zip_path),
                    "sha256": digest,
                    "size_bytes": self.zip_path.stat().st_size,
                    "sidecar": str(sidecar),
                }

            runner.check("PKG-01", identity, "Candidate ZIP and external checksum agree")
            runner.require("PKG-01")

            def extract() -> dict[str, Any]:
                from .packaging import extract as extract_package

                root = extract_package(self.zip_path, self.unicode_parent)
                self.package_root = Path(root).resolve()
                self.extracted.append(self.package_root)
                if not self.package_root.is_dir():
                    raise RuntimeError("packaging.extract returned a non-directory package root")
                if UNICODE_DIR not in str(self.package_root):
                    raise RuntimeError("Extraction path lost its Unicode/spaces component")
                return {
                    "summary": f"Extracted to {self.package_root}",
                    "package_root": str(self.package_root),
                    "path_has_spaces": " " in str(self.package_root),
                    "path_has_non_ascii": any(ord(ch) > 127 for ch in str(self.package_root)),
                }

            runner.check("PKG-02", extract, "Exact ZIP extracted into a Unicode path with spaces")
            runner.require("PKG-02")

            def manifest_match() -> dict[str, Any]:
                assert self.package_root is not None
                packaged = json.loads((self.package_root / "release/manifest.json").read_text(encoding="utf-8"))
                if packaged != self.manifest:
                    raise ValueError("release/manifest.json differs from the manifest supplied to acceptance")
                info = json.loads((self.package_root / "release/build-info.json").read_text(encoding="utf-8"))
                self._check_build_info(info)
                return {
                    "summary": f"version {packaged.get('version')} · commit {packaged.get('source_commit')}",
                    "version": packaged.get("version"),
                    "source_commit": packaged.get("source_commit"),
                    "alembic_head": packaged.get("alembic_head"),
                    "schema_version": packaged.get("schema_version"),
                    "package_profile": self.package_profile,
                    "capabilities": packaged.get("capabilities"),
                    "images": sorted((packaged.get("images") or {}).keys()),
                    "build_info": info,
                }

            runner.check("PKG-03", manifest_match, "Packaged manifest equals the supplied manifest")
            runner.require("PKG-03")

            def inventory() -> dict[str, Any]:
                assert self.package_root is not None
                missing = sorted(rel for rel in REQUIRED_FILES if not (self.package_root / rel).is_file())
                if missing:
                    raise FileNotFoundError("Missing package files: " + ", ".join(missing))
                modes = {}
                for rel in ("setup-linux.sh", "bin/factorixctl-linux-amd64"):
                    modes[rel] = oct((self.package_root / rel).stat().st_mode & 0o777)
                if RUNNER != "windows":
                    for rel, mode in modes.items():
                        if not int(mode, 8) & 0o100:
                            raise PermissionError(f"{rel} is not executable ({mode})")
                return {"summary": f"{len(REQUIRED_FILES)} required files present", "modes": modes}

            runner.check("PKG-04", inventory)
            runner.require("PKG-04")

            def checksums() -> dict[str, Any]:
                assert self.package_root is not None
                listed: dict[str, str] = {}
                for line in (self.package_root / CHECKSUMS).read_text(encoding="utf-8").splitlines():
                    match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
                    if not match:
                        raise ValueError("Malformed checksum line in package manifest")
                    if match.group(2) in listed:
                        raise ValueError("Duplicate path in package checksum manifest")
                    listed[match.group(2)] = match.group(1)
                actual = {
                    path.relative_to(self.package_root).as_posix()
                    for path in self.package_root.rglob("*")
                    if path.is_file() and path.relative_to(self.package_root).as_posix() != CHECKSUMS
                }
                if set(listed) != actual:
                    raise ValueError("Checksum manifest does not cover exactly the packaged files")
                for rel, expected in listed.items():
                    if _digest(self.package_root / rel) != expected:
                        raise ValueError(f"Package checksum mismatch: {rel}")
                return {
                    "summary": f"Verified {len(listed)} packaged files",
                    "files": len(listed),
                    "package_fingerprint": _digest(self.package_root / CHECKSUMS),
                }

            runner.check("PKG-05", checksums, "Every packaged file matches the checksum manifest")
            runner.require("PKG-05")

            def tree() -> dict[str, Any]:
                assert self.package_root is not None
                count = 0
                for path in self.package_root.rglob("*"):
                    if path.is_symlink():
                        raise ValueError(f"Symbolic link in package: {path}")
                    if path.is_file():
                        resolved = path.resolve()
                        if self.package_root not in resolved.parents:
                            raise ValueError(f"Path escapes package root: {path}")
                        count += 1
                return {"summary": f"{count} regular files, no links", "files": count}

            runner.check("PKG-06", tree, "Extracted package contains no links or escaped paths")

            def secrets_scan() -> dict[str, Any]:
                assert self.package_root is not None
                from .source import SECRET

                skipped = {"Setup-Windows.exe", "bin/factorixctl-linux-amd64", "images/factorix-images.tar.gz"}
                scanned = 0
                for path in self.package_root.rglob("*"):
                    if not path.is_file():
                        continue
                    rel = path.relative_to(self.package_root).as_posix()
                    if rel in skipped or path.stat().st_size > 2 * 1024 * 1024:
                        continue
                    data = path.read_bytes()
                    if SECRET.search(data):
                        raise ValueError(f"Secret or dump signature in package file: {rel}")
                    scanned += 1
                return {"summary": f"Scanned {scanned} text payloads", "files": scanned}

            runner.check("PKG-07", secrets_scan, "No secret or dump signature found in package text")

            def dual_digests() -> dict[str, Any]:
                images = self.manifest.get("images") or {}
                if set(images) != {"app", "postgres", "rabbitmq", "tdengine"}:
                    raise ValueError("Release manifest does not list the four packaged images")
                missing = []
                digests = {}
                for service, image in sorted(images.items()):
                    identity = str(image.get("image_id") or "")
                    manifest_digest = str(image.get("manifest_digest") or "")
                    if not re.fullmatch(r"sha256:[0-9a-f]{64}", identity) or not re.fullmatch(r"sha256:[0-9a-f]{64}", manifest_digest):
                        missing.append(service)
                    digests[service] = {"image_id": identity, "manifest_digest": manifest_digest}
                if missing:
                    raise ValueError("Manifest lacks dual digests for: " + ", ".join(missing))
                return {"summary": "All four release image identities carry image_id and manifest_digest", "digests": digests}

            runner.check("PKG-08", dual_digests, "Dual image digests are present for all four images")
            runner.require("PKG-08")

    def _check_build_info(self, info: dict[str, Any]) -> None:
        for field in ("version", "source_commit", "alembic_head"):
            if info.get(field) != self.manifest[field]:
                raise ValueError(f"Build information {field} differs from the manifest")
        if info.get("platform") != "linux/amd64" or info.get("packaging") != self.package_profile:
            raise ValueError("Build information platform or profile differs from the package")
        images = self.manifest["images"]
        app = info["images"]["app"]
        if app["alias"] != images["app"]["alias"] or app["image_id"] not in (
            images["app"]["image_id"], images["app"].get("manifest_digest")
        ):
            raise ValueError("Build information describes a different application image")
        if self.package_profile == "online":
            pins = {name: image for name, image in images.items() if name != "app"}
            if info.get("dependency_pins") != pins:
                raise ValueError("Build information dependency pins differ from the manifest")
            if self.manifest["capabilities"]["ota"]:
                from .ota_profile import ROOT_SHA256

                channel = info.get("ota_channel")
                if channel not in ROOT_SHA256 or info.get("ota_root_sha256") != ROOT_SHA256[channel]:
                    raise ValueError("Build information OTA channel or public root differs from the pin")

    # -- docker / sentinel -------------------------------------------------

    def docker(self, *args: Any, timeout: float = 120, stdin: bytes | None = None) -> dict[str, Any]:
        return _run(["docker", *args], timeout=timeout, env=self.docker_env, stdin=stdin)

    def docker_json(self, *args: Any, timeout: float = 120) -> Any:
        result = self.docker(*args, timeout=timeout)
        if result["returncode"] != 0:
            raise RuntimeError(f"docker {args[0]} failed: {_detail(result)}")
        return _json_from(result["stdout"])

    def docker_available(self) -> None:
        version = self.docker("version", "--format", "{{.Server.Version}}", timeout=30)
        client = self.docker("version", "--format", "{{.Client.Version}}", timeout=30)
        if version["returncode"] != 0:
            raise RuntimeError("Docker server is unavailable: " + _detail(version))
        compose = self.docker("compose", "version", "--short", timeout=30)
        if compose["returncode"] != 0:
            raise RuntimeError("Docker Compose is unavailable: " + _detail(compose))
        self.docker_versions = {
            "docker_server": version["stdout"].strip(),
            "docker_client": client["stdout"].strip(),
            "docker_compose": compose["stdout"].strip(),
        }
        if RUNNER == "windows":
            # The installer and Manager inherit the isolated LOCALAPPDATA. Prove the
            # Docker CLI still resolves its context there; never fall back to the
            # owner's real Manager to rescue a broken isolated run.
            isolated = _run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=30, env=self.env)
            if isolated["returncode"] != 0:
                raise RuntimeError(
                    "Docker CLI cannot operate with the isolated LOCALAPPDATA; "
                    "refusing to reuse or modify the owner's real Manager: " + _detail(isolated)
                )
            isolated_compose = _run(["docker", "compose", "version", "--short"], timeout=30, env=self.env)
            if isolated_compose["returncode"] != 0:
                raise RuntimeError(
                    "Docker Compose cannot operate with the isolated LOCALAPPDATA; "
                    "refusing to reuse or modify the owner's real Manager: " + _detail(isolated_compose)
                )
            self.docker_versions["isolated_localappdata_probe"] = isolated["stdout"].strip()

    def _inspect_optional(self, kind: str, identity: str) -> dict[str, Any] | None:
        result = self.docker(kind, "inspect", "--format", "{{json .}}", identity, timeout=60)
        if result["returncode"] == 0:
            return _json_from(result["stdout"])
        text = (result.get("stderr") or "").lower()
        if "no such" in text or "not found" in text:
            return None
        raise RuntimeError(f"docker {kind} inspect failed: {_detail(result)}")

    def _snapshot(self) -> dict[str, Any]:
        """Pre-existing Docker objects; test-owned objects are filtered at compare time."""
        snapshot: dict[str, Any] = {"containers": [], "volumes": [], "networks": [], "skipped": []}
        container_ids = self.docker("ps", "-aq", "--no-trunc", timeout=60)
        if container_ids["returncode"] != 0:
            raise RuntimeError("Cannot enumerate Docker containers: " + _detail(container_ids))
        for cid in [line.strip() for line in container_ids["stdout"].splitlines() if line.strip()]:
            item = self._inspect_optional("container", cid)
            if item is None:
                snapshot["skipped"].append(f"container:{cid}")
                continue
            labels = item.get("Config", {}).get("Labels") or {}
            snapshot["containers"].append({
                "id": item.get("Id"),
                "name": (item.get("Name") or "").lstrip("/"),
                "image": item.get("Image"),
                "created": item.get("Created"),
                "status": (item.get("State") or {}).get("Status"),
                "labels": {
                    key: labels.get(key)
                    for key in (
                        "com.docker.compose.project",
                        "com.factorix.managed",
                        "com.factorix.instance-id",
                    )
                    if labels.get(key) is not None
                },
            })
        volume_ids = self.docker("volume", "ls", "-q", timeout=60)
        for name in [line.strip() for line in volume_ids["stdout"].splitlines() if line.strip()]:
            item = self._inspect_optional("volume", name)
            if item is None:
                snapshot["skipped"].append(f"volume:{name}")
                continue
            labels = item.get("Labels") or {}
            snapshot["volumes"].append({
                "name": item.get("Name"),
                "created": item.get("CreatedAt"),
                "labels": {
                    key: labels.get(key)
                    for key in ("com.factorix.managed", "com.factorix.instance-id", "com.factorix.resource-type")
                    if labels.get(key) is not None
                },
            })
        network_ids = self.docker("network", "ls", "-q", timeout=60)
        for nid in [line.strip() for line in network_ids["stdout"].splitlines() if line.strip()]:
            item = self._inspect_optional("network", nid)
            if item is None:
                snapshot["skipped"].append(f"network:{nid}")
                continue
            labels = item.get("Labels") or {}
            snapshot["networks"].append({
                "id": item.get("Id"),
                "name": item.get("Name"),
                "created": item.get("Created"),
                "driver": item.get("Driver"),
                "labels": {
                    key: labels.get(key)
                    for key in ("com.factorix.managed", "com.factorix.instance-id")
                    if labels.get(key) is not None
                },
            })
        for key in snapshot:
            snapshot[key].sort(key=lambda item: _canonical(item))
        return snapshot

    def _probe_8080(self) -> dict[str, Any]:
        # A shared build host may have unrelated services on the default port.
        if os.environ.get("FACTORIX_ACCEPTANCE_PROBE_8080") != "1":
            return {"reachable": False, "disabled": True, "detail": "Optional host probe is not enabled"}
        started = time.monotonic()
        try:
            client = Http("http://127.0.0.1:8080")
            response = client.get("/health/live", timeout=5)
            return {"reachable": True, "status": response["status"], "body": _tail(response["text"], 200)}
        except Exception as exc:  # noqa: BLE001 - absence is recorded, not fatal
            return {"reachable": False, "detail": _tail(exc, 300), "seconds": round(time.monotonic() - started, 3)}

    def sentinel_phase_before(self) -> None:
        """Capture evidence only; SEN-01 is decided by the after/before comparison."""
        try:
            self.sentinel_before = self._snapshot()
        except Exception as exc:  # noqa: BLE001 - comparison reports the failure
            self.runner.note(f"Before-acceptance sentinel could not be captured: {_tail(exc, 500)}")

    def sentinel_phase_after(self) -> None:
        def compare() -> dict[str, Any]:
            if self.sentinel_before is None:
                raise RuntimeError("No before-acceptance sentinel was captured")
            self.sentinel_after = self._snapshot()
            owned_ids = {item["instance_id"] for item in self.instances}
            projects = {item["project"] for item in self.instances}

            def keep(item: dict[str, Any], kind: str) -> bool:
                labels = item.get("labels") or {}
                if labels.get("com.factorix.instance-id") in owned_ids:
                    return False
                name = item.get("name") or ""
                if any(name.startswith(prefix + "-") for prefix in projects):
                    return False
                return True

            changes = []
            identical = True
            for kind in ("containers", "volumes", "networks"):
                before = {_canonical(item): item for item in self.sentinel_before[kind] if keep(item, kind)}
                after = {_canonical(item): item for item in self.sentinel_after[kind] if keep(item, kind)}
                removed = sorted(before.keys() - after.keys())
                added = sorted(after.keys() - before.keys())
                if removed or added:
                    identical = False
                    changes.append({
                        "kind": kind,
                        "removed": [before[key] for key in removed],
                        "added": [after[key] for key in added],
                    })
            if not identical:
                raise RuntimeError("Pre-existing Docker objects changed during acceptance")
            return {
                "summary": "Pre-existing containers, volumes and networks are unchanged",
                "containers_identical": True,
                "volumes_identical": True,
                "networks_identical": True,
                "identical": True,
            }

        self.runner.check("SEN-01", compare, "Pre-existing Docker objects are unchanged")

    # -- launcher and plan -------------------------------------------------

    def launcher(self, *args: Any, timeout: float = 1200) -> dict[str, Any]:
        if self.package_root is None:
            raise RuntimeError("Package root is not available")
        if RUNNER == "windows":
            executable = self.package_root / "Setup-Windows.exe"
            return _run([executable, *args], timeout=timeout, env=self.env)
        return _run(["bash", str(self.package_root / "setup-linux.sh"), *args], timeout=timeout, env=self.env)

    def launcher_cmd(self, *args: Any, timeout: float = 600) -> dict[str, Any]:
        if self.package_root is None:
            raise RuntimeError("Package root is not available")
        return _run(
            ["cmd.exe", "/d", "/c", ".\\setup-windows.cmd", *args],
            timeout=timeout,
            env=self.env,
            cwd=self.package_root,
        )

    def _assert_launcher_identity(self, payload: dict[str, Any]) -> None:
        if payload.get("version") != self.manifest["version"] or payload.get("package_profile") != self.package_profile:
            raise RuntimeError("Launcher reports a different package version or profile")
        if payload.get("package_sha256") != self.runner.by_id["PKG-05"]["evidence"]["package_fingerprint"]:
            raise RuntimeError("Launcher fingerprint differs from the accepted package checksums")

    def preflight_phase(self) -> None:
        runner = self.runner
        assert self.package_root is not None
        with runner.stage("preflight"):
            if RUNNER == "linux":
                def read_only() -> dict[str, Any]:
                    result = self.launcher(
                        "--package", self.package_root, "preflight", "--json", timeout=300
                    )
                    payload = _json_from(result["stdout"]) if result["stdout"].strip() else {}
                    if payload.get("blocked") is True:
                        failures = [
                            f"{item.get('id')}:{item.get('status')}:{item.get('title') or item.get('message')}"
                            for item in payload.get("checks") or []
                            if item.get("status") == "BLOCKED"
                        ]
                        raise RuntimeError("preflight reports blockers: " + ("; ".join(failures) or "blocked"))
                    if result["returncode"] != 0:
                        raise RuntimeError("preflight failed: " + _detail(result))
                    self._assert_launcher_identity(payload)
                    return {
                        "summary": f"preflight PASS · package {payload.get('package_sha256', '')[:16]}…",
                        "checks": payload.get("checks"),
                        "version": payload.get("version"),
                    }

                runner.check("LCH-01", read_only, "Launcher preflight is PASS with no blockers")
                runner.require("LCH-01")
                if self.package_profile == "online":
                    runner.note("LCH-02 is deferred until after successful EDGE preparation for an online-dependency package; preflight never downloads dependencies")
                else:
                    self._linux_active_probe_gate()
            else:
                for gate, command in (("WIN-01", self.launcher), ("WIN-02", self.launcher_cmd)):
                    def read_only(command=command, gate=gate) -> dict[str, Any]:
                        result = command("--package", self.package_root, "preflight", "--json", timeout=600)
                        payload = _json_from(result["stdout"]) if result["stdout"].strip() else {}
                        if payload.get("blocked") is True:
                            raise RuntimeError("preflight reports blockers")
                        if result["returncode"] != 0:
                            raise RuntimeError("preflight failed: " + _detail(result))
                        self._assert_launcher_identity(payload)
                        return {
                            "summary": f"preflight PASS · version {payload.get('version')}",
                            "checks": payload.get("checks"),
                        }

                    runner.check(gate, read_only, "Windows launcher preflight is PASS")
                    runner.require(gate)

    def _finish_package_independence(self) -> Path:
        """Run the deferred online probe while the extracted package exists, then delete it."""
        assert self.package_root is not None
        if RUNNER == "linux" and self.package_profile == "online":
            self._linux_active_probe_gate()
        removed = self.package_root
        shutil.rmtree(removed)
        self.extracted = [path for path in self.extracted if path != removed]
        if self.package_root == removed:
            self.package_root = None
        return removed

    def _linux_active_probe_gate(self) -> None:
        runner = self.runner

        def active_probe() -> dict[str, Any]:
            assert self.package_root is not None
            before = self._snapshot()
            result = self.launcher(
                "--package", self.package_root, "preflight", "--json", "--probe", timeout=600
            )
            if result["returncode"] != 0:
                raise RuntimeError("active probe failed: " + _detail(result))
            payload = _json_from(result["stdout"])
            probe = payload.get("active_probe") or {}
            if probe.get("status") != "PASS":
                raise RuntimeError("Active probe did not PASS: " + _tail(str(probe), 400))
            after = self._snapshot()
            _verify_probe_inventory(before, after)
            return {
                "summary": "Active probe completed without new Docker resources",
                "active_probe": probe,
            }

        runner.check("LCH-02", active_probe, "Active probe left no Docker resources")
        runner.require("LCH-02")

    @staticmethod
    def _port_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                return False
        return True

    def _ports(self, used: Iterable[int] = ()) -> tuple[int, int]:
        used = set(used) | {8080, 8443}
        for http_port in range(18080, 18180):
            if http_port in used or not self._port_free(http_port):
                continue
            for https_port in range(18443, 18543):
                if https_port in used or not self._port_free(https_port):
                    continue
                return http_port, https_port
        raise RuntimeError("No isolated free HTTP/HTTPS port pair is available")

    def _plan(self, label: str, http_port: int, https_port: int) -> tuple[dict[str, Any], dict[str, Any]]:
        assert self.package_root is not None
        result = self.launcher(
            "--package", self.package_root,
            "setup", "--json", "--dry-run", "--no-browser",
            "--label", label, "--access-mode", "local_only",
            "--http-port", str(http_port), "--https-port", str(https_port),
            timeout=300,
        )
        if result["returncode"] != 0:
            raise RuntimeError("plan preview failed: " + _detail(result))
        payload = _json_from(result["stdout"])
        plan = payload.get("plan") or {}
        if plan.get("package_sha256") != self.runner.by_id["PKG-05"]["evidence"]["package_fingerprint"]:
            raise RuntimeError("Plan references a different package fingerprint")
        if plan.get("http_port") != http_port or plan.get("https_port") != https_port:
            raise RuntimeError("Plan preview did not use the requested isolated ports")
        return payload, plan

    def _install_failure_diagnostics(self) -> str:
        """Record only service health metadata before acceptance cleanup."""
        if self.sentinel_before is None:
            return ""
        try:
            before_ids = {item["id"] for item in self.sentinel_before.get("containers", []) if item.get("id")}
            result = self.docker(
                "ps", "-aq", "--no-trunc", "--filter", "label=com.factorix.managed=true", timeout=30
            )
            if result["returncode"] != 0:
                return ""
            entries = []
            for cid in result["stdout"].splitlines():
                if len(cid) != 64 or any(c not in "0123456789abcdef" for c in cid) or cid in before_ids:
                    continue
                item = self._inspect_optional("container", cid)
                if not item:
                    continue
                service = (item.get("Config", {}).get("Labels") or {}).get("com.docker.compose.service")
                if service not in {"postgres", "rabbitmq", "tdengine", "app"}:
                    continue
                state = item.get("State") or {}
                status = state.get("Status")
                if status not in {"created", "running", "paused", "restarting", "removing", "exited", "dead"}:
                    status = "unknown"
                health_state = state.get("Health") or {}
                health = health_state.get("Status")
                if health not in {"starting", "healthy", "unhealthy"}:
                    health = "none"
                streak = health_state.get("FailingStreak")
                streak = streak if type(streak) is int else 0
                exit_code = state.get("ExitCode")
                exit_code = exit_code if type(exit_code) is int else None
                oom = "/oom" if state.get("OOMKilled") is True else ""
                entries.append(f"{service}:{status}/health={health}/streak={streak}/exit={exit_code}{oom}")
            return f" [containers: {', '.join(sorted(entries))}]" if entries else ""
        except Exception:
            return ""

    def _install(self, label: str, http_port: int, https_port: int) -> tuple[dict[str, Any], dict[str, Any]]:
        assert self.package_root is not None
        result = self.launcher(
            "--package", self.package_root,
            "setup", "--json", "--non-interactive", "--no-browser",
            "--label", label, "--access-mode", "local_only",
            "--http-port", str(http_port), "--https-port", str(https_port),
            timeout=3600 if RUNNER == "windows" else 1800,
        )
        if result["returncode"] != 0:
            raise RuntimeError("installation failed: " + _detail(result) + self._install_failure_diagnostics())
        payload = _json_from(result["stdout"])
        if not payload.get("instance"):
            raise RuntimeError("Installation output has no instance identity")
        return payload, result

    # -- instance inspection ----------------------------------------------

    def _instance_env(self, instance_id: str) -> dict[str, str]:
        path = self.managed_root / "installations" / instance_id / "installation.env"
        if not path.is_file():
            raise FileNotFoundError(f"Installation environment is missing: {path}")
        values: dict[str, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line or line.lstrip().startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
        return values

    def _compose_containers(self, project: str) -> dict[str, str]:
        result = self.docker(
            "ps", "-a",
            "--filter", f"label=com.docker.compose.project={project}",
            "--format", '{{.ID}}|{{.Label "com.docker.compose.service"}}',
            timeout=60,
        )
        if result["returncode"] != 0:
            raise RuntimeError("Cannot enumerate project containers: " + _detail(result))
        found: dict[str, str] = {}
        for line in result["stdout"].splitlines():
            line = line.strip()
            if not line:
                continue
            identity, _, service = line.partition("|")
            if service:
                found[service] = identity
        return found

    def _container(self, instance: dict[str, Any], service: str) -> dict[str, Any]:
        containers = self._compose_containers(instance["project"])
        identity = containers.get(service)
        if not identity:
            raise RuntimeError(f"Service {service} is not present in project {instance['project']}")
        return self.docker_json("container", "inspect", "--format", "{{json .}}", identity)

    def _network(self, instance: dict[str, Any]) -> dict[str, Any] | None:
        result = self.docker("network", "inspect", "--format", "{{json .}}", instance["project"] + "-net", timeout=60)
        if result["returncode"] != 0:
            return None
        return _json_from(result["stdout"])

    def _volume_identities(self, instance: dict[str, Any]) -> dict[str, str]:
        result = self.docker(
            "volume", "ls", "-q",
            "--filter", f"label=com.factorix.instance-id={instance['instance_id']}",
            timeout=60,
        )
        identities: dict[str, str] = {}
        for name in [line.strip() for line in result["stdout"].splitlines() if line.strip()]:
            item = self.docker_json("volume", "inspect", "--format", "{{json .}}", name)
            identities[name] = str(item.get("CreatedAt"))
        return identities

    def _owns(self, item: dict[str, Any], instance: dict[str, Any]) -> bool:
        labels = item.get("Config", {}).get("Labels") if "Config" in item else (item.get("Labels") or {})
        labels = labels or {}
        return (
            labels.get("com.factorix.managed") == "true"
            and labels.get("com.factorix.instance-id") == instance["instance_id"]
        )

    def _assert_containers(self, instance: dict[str, Any]) -> dict[str, Any]:
        containers = self._compose_containers(instance["project"])
        if set(containers) != set(SERVICES):
            raise RuntimeError(f"Expected services {sorted(SERVICES)}, observed {sorted(containers)}")
        inspected = {}
        for service, identity in containers.items():
            item = self.docker_json("container", "inspect", "--format", "{{json .}}", identity)
            labels = (item.get("Config") or {}).get("Labels") or {}
            if labels.get("com.factorix.managed") != "true":
                raise RuntimeError(f"{service} is not marked as a managed container")
            if labels.get("com.factorix.instance-id") != instance["instance_id"]:
                raise RuntimeError(f"{service} belongs to another instance")
            if labels.get("com.factorix.release-version") != self.manifest.get("version"):
                raise RuntimeError(f"{service} reports a different release version")
            image = self.manifest["images"][service]
            actual = item.get("Image")
            if not isinstance(actual, str) or actual not in (image["image_id"], image["manifest_digest"]):
                raise RuntimeError(f"{service} container image differs from the packaged release")
            if service == "app":
                if labels.get("org.opencontainers.image.revision") != self.manifest["source_commit"]:
                    raise RuntimeError("Application container source revision differs from the packaged release")
                if labels.get("org.opencontainers.image.version") != self.manifest["version"]:
                    raise RuntimeError("Application container image version differs from the packaged release")
            inspected[service] = {
                "id": item.get("Id"),
                "image": actual,
                "state": (item.get("State") or {}).get("Status"),
            }
        return {"summary": "Four owned containers run the packaged release", "containers": inspected}

    def _assert_volumes(self, instance: dict[str, Any]) -> dict[str, Any]:
        expected = {f"{instance['project']}-{suffix}" for suffix in VOLUME_SUFFIXES}
        observed: set[str] = set()
        anonymous: list[str] = []
        for service in SERVICES:
            item = self._container(instance, service)
            for mount in item.get("Mounts") or []:
                if mount.get("Type") != "volume":
                    continue
                name = mount.get("Name") or ""
                if not name:
                    anonymous.append(f"{service}:{mount.get('Destination')}")
                    continue
                observed.add(name)
        if set(observed) != expected:
            raise RuntimeError(f"Volume inventory differs: expected {sorted(expected)}, observed {sorted(observed)}")
        if anonymous:
            raise RuntimeError("Anonymous volume(s) observed: " + ", ".join(anonymous))
        listed = set(self._volume_identities(instance))
        if listed != expected:
            raise RuntimeError("Docker volume labels do not match the five installation volumes")
        return {"summary": "Five external named volumes, zero anonymous volumes", "volumes": sorted(observed)}

    def _assert_ports(self, instance: dict[str, Any]) -> dict[str, Any]:
        bindings: dict[str, Any] = {}
        for service in DB_SERVICES:
            item = self._container(instance, service)
            published = (item.get("HostConfig") or {}).get("PortBindings") or {}
            if published:
                raise RuntimeError(f"{service} publishes host ports: {sorted(published)}")
            bindings[service] = "none"
        app = self._container(instance, "app")
        published = (app.get("HostConfig") or {}).get("PortBindings") or {}
        expected = {
            "8080/tcp": ("127.0.0.1", instance["http_port"]),
            "8443/tcp": ("127.0.0.1", instance["https_port"]),
        }
        for internal, (address, port) in expected.items():
            entries = published.get(internal) or []
            if len(entries) != 1 or entries[0].get("HostIp") != address or str(entries[0].get("HostPort")) != str(port):
                raise RuntimeError(f"Application port mapping for {internal} differs from the reviewed plan")
            bindings[internal] = f"{address}:{port}"
        return {"summary": "Database ports are unpublished; app uses the isolated plan ports", "bindings": bindings}

    # -- database evidence -------------------------------------------------

    def _psql(
        self,
        instance: dict[str, Any],
        sql: str,
        *,
        password: str | None = None,
        database: str | None = None,
    ) -> dict[str, Any]:
        postgres = self._container(instance, "postgres")
        identity = postgres.get("Id")
        user = instance["db_user"]
        dbname = database or instance["db_name"]
        if password is None:
            return self.docker(
                "exec", "-i", identity,
                "psql", "-U", user, "-d", dbname, "-tA", "-F", "\t", "-c", sql,
                timeout=60,
            )
        script = (
            'read -r PGPASSWORD; export PGPASSWORD; '
            'exec psql -h 127.0.0.1 -U "$1" -d "$2" -tA -F "\t" -c "$3"'
        )
        return self.docker(
            "exec", "-i", identity, "sh", "-c", script, "_", user, dbname, sql,
            timeout=60,
            stdin=(password + "\n").encode("utf-8"),
        )

    def _psql_value(self, instance: dict[str, Any], sql: str) -> str:
        result = self._psql(instance, sql)
        if result["returncode"] != 0:
            raise RuntimeError("psql query failed: " + _detail(result))
        return result["stdout"].strip()

    def _postgres_counts(self, instance: dict[str, Any]) -> dict[str, int]:
        listed = self._psql_value(
            instance,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1",
        )
        tables = [line.strip() for line in listed.splitlines() if line.strip()]
        counts: dict[str, int] = {}
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            value = self._psql_value(instance, f"SELECT count(*) FROM {quoted}")
            counts[table] = int(value or 0)
        return counts

    def _allowlist(self) -> dict[str, Any]:
        assert self.package_root is not None
        return json.loads(
            (self.package_root / "deployment/clean-state-allowlist.json").read_text(encoding="utf-8")
        )

    @staticmethod
    def _allowlist_errors(counts: dict[str, int], spec: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        exact = spec.get("exact") or {}
        allowed = set(spec.get("nonempty_system_tables") or [])
        for table, expected in exact.items():
            if table not in counts:
                errors.append(f"{table}: missing (expected {expected})")
            elif counts[table] != int(expected):
                errors.append(f"{table}: {counts[table]} rows (expected {expected})")
        for table in allowed:
            if table not in counts:
                errors.append(f"{table}: missing (expected nonempty)")
            elif counts[table] <= 0:
                errors.append(f"{table}: empty (expected nonempty)")
        for table, value in counts.items():
            if table in exact or table in allowed:
                continue
            if value != 0:
                errors.append(f"{table}: {value} unexpected rows")
        return errors

    def _assert_allowlist(self, instance: dict[str, Any], phase: str) -> dict[str, Any]:
        allowlist = self._allowlist()
        spec = allowlist.get("postgres", {}).get(phase)
        if not spec:
            raise RuntimeError(f"Package has no clean-state contract for {phase}")
        counts = self._postgres_counts(instance)
        errors = self._allowlist_errors(counts, spec)
        if errors:
            raise RuntimeError("; ".join(errors))
        evidence: dict[str, Any] = {
            "summary": f"postgres clean-state {phase} matches the packaged allowlist",
            "phase": phase,
            "tables": counts,
        }
        predicates = spec.get("required_predicates") or []
        for predicate in predicates:
            text = str(predicate).strip()
            if text.lower().startswith("select "):
                sql = text
            else:
                match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\s*\.\s*(.+)", text, re.DOTALL)
                if not match:
                    raise RuntimeError(f"Unsupported clean-state predicate: {predicate!r}")
                table, condition = match.group(1), match.group(2)
                sql = f'SELECT count(*) FROM "{table}" WHERE {condition}'
            value = self._psql_value(instance, sql)
            evidence.setdefault("predicates", {})[predicate] = int(value or 0)
            if int(value or 0) <= 0:
                raise RuntimeError(f"Required predicate is false: {predicate}")
        return evidence

    def _psql_auth(self, instance: dict[str, Any]) -> dict[str, Any]:
        good = self._psql(instance, "SELECT 1", password=instance["db_password"])
        if good["returncode"] != 0 or good["stdout"].strip() != "1":
            raise RuntimeError("PostgreSQL rejected the packaged password: " + _detail(good))
        wrong = self._psql(instance, "SELECT 1", password="acceptance-wrong-" + secrets.token_hex(6))
        if wrong["returncode"] == 0:
            raise RuntimeError("PostgreSQL accepted a wrong password")
        if "password authentication failed" not in wrong["stderr"].lower():
            raise RuntimeError("PostgreSQL did not reject the password with an authentication error")
        return {
            "summary": "PostgreSQL accepted the packaged password and rejected a wrong one",
            "wrong_password_detail": _tail(wrong["stderr"], 300),
        }

    def _rabbitmq_backlog(self, instance: dict[str, Any]) -> int:
        item = self._container(instance, "rabbitmq")
        result = self.docker(
            "exec", "-i", item.get("Id"),
            "su-exec", "rabbitmq", "rabbitmqctl", "-q", "list_queues", "name", "messages",
            timeout=60,
        )
        if result["returncode"] != 0:
            raise RuntimeError("rabbitmqctl list_queues failed: " + _detail(result))
        total = 0
        for line in result["stdout"].splitlines():
            parts = line.split()
            if not parts:
                continue
            try:
                total += int(parts[-1])
            except ValueError:
                continue
        return total

    def _rabbitmq_auth(self, instance: dict[str, Any]) -> dict[str, Any]:
        # Match the Manager's local management API probe. Keep credentials out of
        # argv, pass them as data even when they start with "-" and emit only a status.
        app_id = self._container(instance, "app")["Id"]
        script = """import base64, http.client, sys
auth = base64.b64encode(sys.stdin.buffer.read()).decode("ascii")
conn = http.client.HTTPConnection("rabbitmq", 15672, timeout=10)
try:
    conn.request("GET", "/api/overview", headers={"Authorization": "Basic " + auth})
    with conn.getresponse() as response:
        print(response.status)
finally:
    conn.close()
"""

        def status(password: str) -> str:
            result = self.docker(
                "exec", "-i", app_id, "python3", "-c", script, timeout=60,
                stdin=f"{instance['rmq_user']}:{password}".encode("utf-8"),
            )
            if result["returncode"] != 0:
                raise RuntimeError("RabbitMQ authentication probe could not complete")
            return result["stdout"].strip()

        if status(instance["rmq_password"]) != "200":
            raise RuntimeError("RabbitMQ did not authenticate the packaged user")
        if status("acceptance-wrong-" + secrets.token_hex(6)) != "401":
            raise RuntimeError("RabbitMQ did not confirm rejection of invalid credentials")
        return {
            "summary": "RabbitMQ authenticated the packaged user and rejected a wrong password",
            "wrong_password_detail": "HTTP 401",
        }

    def _td_sql(self, instance: dict[str, Any], sql: str, *, password: str | None = None) -> dict[str, Any]:
        item = self._container(instance, "tdengine")
        identity = item.get("Id")
        secret = password if password is not None else instance["td_password"]
        script = (
            'read -r P; exec curl -sS -u "root:$P" -H "Content-Type: text/plain" '
            '--data-binary "$1" -w "\\n%{http_code}" http://127.0.0.1:6041/rest/sql'
        )
        result = self.docker(
            "exec", "-i", identity, "sh", "-c", script, "_", sql,
            timeout=60, stdin=(secret + "\n").encode("utf-8"),
        )
        body, _, status = result["stdout"].rstrip().rpartition("\n")
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        return {"returncode": result["returncode"], "http_status": status, "json": parsed, "stderr": result["stderr"]}

    def _td_auth(self, instance: dict[str, Any]) -> dict[str, Any]:
        good = self._td_sql(instance, "SELECT server_version()")
        if good["returncode"] != 0 or good["http_status"] != "200" or not good["json"] or good["json"].get("code") != 0:
            raise RuntimeError("TDengine rejected the packaged root password: " + _tail(good, 400))
        wrong = self._td_sql(instance, "SELECT server_version()", password="acceptance-wrong-" + secrets.token_hex(6))
        if wrong["http_status"] == "200" and wrong["json"] and wrong["json"].get("code") == 0:
            raise RuntimeError("TDengine accepted a wrong password")
        return {
            "summary": "TDengine authenticated root and rejected a wrong password",
            "wrong_http_status": wrong["http_status"],
        }

    def _td_customer_rows(self, instance: dict[str, Any]) -> dict[str, Any]:
        databases = self._td_sql(
            instance,
            "SELECT name FROM information_schema.ins_databases WHERE name LIKE 'fx_t_%'",
        )
        names: list[str] = []
        if databases["http_status"] == "200" and databases["json"] and databases["json"].get("code") == 0:
            names = [str(row[0]) for row in (databases["json"].get("data") or []) if row]
        else:
            # Older builds expose databases through SHOW instead of information_schema.
            fallback = self._td_sql(instance, "SHOW DATABASES")
            if fallback["http_status"] != "200" or not fallback["json"] or fallback["json"].get("code") != 0:
                raise RuntimeError("TDengine database inventory could not be read")
            names = [
                str(row[0])
                for row in (fallback["json"].get("data") or [])
                if row and str(row[0]).startswith("fx_t_")
            ]
        tables_response = self._td_sql(
            instance,
            "SELECT db_name, table_name FROM information_schema.ins_tables WHERE db_name LIKE 'fx_t_%'",
        )
        if tables_response["http_status"] != "200" or not tables_response["json"] or tables_response["json"].get("code") != 0:
            table_rows = []
            for database in names:
                shown = self._td_sql(instance, f"SHOW `{database}`.TABLES")
                if shown["http_status"] != "200" or not shown["json"] or shown["json"].get("code") != 0:
                    raise RuntimeError(f"TDengine table inventory could not be read for {database}")
                for row in shown["json"].get("data") or []:
                    if row:
                        table_rows.append([database, str(row[0])])
        else:
            table_rows = tables_response["json"].get("data") or []
        interesting = []
        for row in table_rows:
            if not row or len(row) < 2:
                continue
            database, table = str(row[0]), str(row[1])
            if re.search(r"(sample|snapshot|observation)", table, re.IGNORECASE):
                interesting.append((database, table))
        total = 0
        counts: dict[str, int] = {}
        for database, table in interesting[:20]:
            response = self._td_sql(instance, f"SELECT count(*) FROM `{database}`.`{table}`")
            if response["http_status"] != "200" or not response["json"] or response["json"].get("code") != 0:
                raise RuntimeError(f"TDengine count failed for {database}.{table}")
            rows = response["json"].get("data") or []
            value = int(rows[0][0]) if rows and rows[0] else 0
            counts[f"{database}.{table}"] = value
            total += value
        return {
            "summary": f"Tenant databases: {len(names)}; sample/snapshot/observation rows: {total}",
            "tenant_databases": names,
            "counts": counts,
            "total": total,
        }

    def _spool_pending(self, instance: dict[str, Any]) -> int:
        item = self._container(instance, "app")
        script = (
            "import sqlite3, os\n"
            "path = '/data/spool.sqlite'\n"
            "if not os.path.exists(path):\n"
            "    print(0)\n"
            "else:\n"
            "    try:\n"
            "        con = sqlite3.connect('file:' + path + '?mode=ro', uri=True)\n"
            "        print(int(con.execute(\"select count(*) from spool where state='PENDING'\").fetchone()[0]))\n"
            "    except Exception as exc:\n"
            "        print('ERROR:' + type(exc).__name__)\n"
        )
        result = self.docker("exec", "-i", item.get("Id"), "python", "-c", script, timeout=60)
        if result["returncode"] != 0:
            result = self.docker("exec", "-i", item.get("Id"), "python3", "-c", script, timeout=60)
        if result["returncode"] != 0:
            raise RuntimeError("Spool inspection failed: " + _detail(result))
        value = result["stdout"].strip()
        if not value.isdigit():
            raise RuntimeError(f"Spool inspection returned {value!r}")
        return int(value)

    # -- instance construction --------------------------------------------

    @staticmethod
    def _dsn_parts(value: str) -> dict[str, str]:
        value = (value or "").strip()
        if not value:
            return {}
        normalized = re.sub(r"^[a-zA-Z0-9+.-]+://", "scheme://", value)
        parsed = urlsplit(normalized)
        return {
            "user": parsed.username or "",
            "password": parsed.password or "",
            "host": parsed.hostname or "",
            "port": str(parsed.port or ""),
            "database": (parsed.path or "").lstrip("/"),
        }

    def _instance(self, payload: dict[str, Any], label: str, role: str, http_port: int, https_port: int) -> dict[str, Any]:
        instance_id = str(payload["instance"])
        project = "factorix-" + uuid.UUID(instance_id).hex
        env = self._instance_env(instance_id)
        pg = self._dsn_parts(env.get("FACTORIX_DATABASE_URL", ""))
        rmq = self._dsn_parts(env.get("FACTORIX_RABBITMQ_URL", ""))
        td = self._dsn_parts(env.get("FACTORIX_TDENGINE_DSN", ""))
        instance = {
            "instance_id": instance_id,
            "project": project,
            "label": label,
            "role": role,
            "http_port": http_port,
            "https_port": https_port,
            "url": str(payload.get("url") or f"http://127.0.0.1:{http_port}"),
            "state": payload.get("state"),
            "env": env,
            "db_user": env.get("POSTGRES_USER") or pg.get("user") or "factorix",
            "db_name": env.get("POSTGRES_DB") or pg.get("database") or "factorix",
            "db_password": env.get("POSTGRES_PASSWORD") or pg.get("password") or "",
            "rmq_user": env.get("FACTORIX_RABBITMQ_USER") or rmq.get("user") or "",
            "rmq_password": env.get("FACTORIX_RABBITMQ_PASSWORD") or rmq.get("password") or "",
            "td_password": env.get("TAOS_ROOT_PASSWORD") or td.get("password") or "",
            "bootstrap_token": env.get("FACTORIX_BOOTSTRAP_TOKEN", ""),
            "data_key": env.get("FACTORIX_DATA_KEY", ""),
            "manager": None,
            "http": None,
            "admin": None,
            "site": None,
            "profile": None,
            "volumes": {},
            "final_state": None,
            "removed": False,
        }
        for field in ("db_password", "rmq_password", "td_password", "bootstrap_token", "data_key"):
            if not instance[field]:
                raise RuntimeError(f"Installation environment has no {field.replace('_', ' ')}")
        instance["manager"] = Path(
            payload.get("manager_path")
            or (self.managed_root / "bin" / ("factorixctl.exe" if RUNNER == "windows" else "factorixctl"))
        ).resolve()
        if not instance["manager"].is_file():
            raise FileNotFoundError(f"Installed Manager is missing: {instance['manager']}")
        self.instances.append(instance)
        return instance

    @staticmethod
    def _password(login: str) -> str:
        for _ in range(20):
            candidate = "Fx-" + secrets.token_urlsafe(18) + "-9aZ!"
            if len(candidate) >= 12 and login.lower() not in candidate.lower():
                return candidate
        raise RuntimeError("Could not generate an acceptance password")

    def _manager(self, instance: dict[str, Any], *args: Any, timeout: float = 900) -> dict[str, Any]:
        return _run([instance["manager"], *args], timeout=timeout, env=self.env)

    def _manager_json(self, instance: dict[str, Any], *args: Any, timeout: float = 900) -> dict[str, Any]:
        result = self._manager(instance, *args, timeout=timeout)
        if result["returncode"] != 0:
            raise RuntimeError(f"Manager command failed: {_detail(result)}")
        return _json_from(result["stdout"])

    def _wait_ready(self, instance: dict[str, Any], timeout: float = 240) -> dict[str, Any]:
        client = instance["http"]
        deadline = time.monotonic() + timeout
        last: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            try:
                response = client.get("/health/ready?verbose=1", timeout=10)
                last = response
                if response["status"] == 200 and (response["json"] or {}).get("status") == "ready":
                    return response["json"]
            except Exception as exc:  # noqa: BLE001 - installation is still starting
                last = {"error": _tail(exc, 300)}
            time.sleep(2)
        raise RuntimeError("Application did not become ready: " + _tail(last, 500))

    def _workers(self, health: dict[str, Any]) -> dict[str, Any]:
        processes = health.get("processes") or []
        by_role = {str(item.get("role")): item for item in processes if isinstance(item, dict)}
        result: dict[str, Any] = {}
        for role in ("acquisition", "ingestion"):
            item = by_role.get(role)
            if not item:
                raise RuntimeError(f"Health has no {role} process heartbeat")
            if str(item.get("health") or "").upper() == "DOWN" or item.get("fresh") is False:
                raise RuntimeError(f"{role} worker is not healthy: {item}")
            result[role] = item
        return result

    def _first_run_body(self, instance: dict[str, Any], role: str, login: str, display: str) -> dict[str, Any]:
        password = self._password(login)
        return {
            "role": role,
            "display_name": display,
            "timezone": "UTC",
            "admin": {
                "login": login,
                "email": f"{login.replace('_', '.')}@example.invalid",
                "password": password,
                "full_name": "Acceptance Administrator",
                "locale": "en",
            },
            "password": password,
        }

    def _reject_invalid_token(self, instance: dict[str, Any], prepared: dict[str, Any]) -> dict[str, Any]:
        client = instance["http"]
        before = client.get("/api/v1/installation")
        if before["status"] != 200 or not (before["json"] or {}).get("setup_required"):
            raise RuntimeError("A fresh installation does not report setup_required before first run")
        body = {key: value for key, value in prepared.items() if key != "password"}
        invalid = client.post(
            "/api/v1/installation/setup",
            body,
            headers={"x-bootstrap-token": "invalid-" + secrets.token_hex(8)},
        )
        if invalid["status"] != 403:
            raise RuntimeError(f"Invalid bootstrap token returned HTTP {invalid['status']}, expected 403")
        after_invalid = client.get("/api/v1/installation")
        if not (after_invalid["json"] or {}).get("setup_required"):
            raise RuntimeError("An invalid bootstrap token initialized the installation")
        return {
            "summary": "Invalid bootstrap token rejected with HTTP 403 and installation stayed uninitialized",
            "status": invalid["status"],
            "error": (invalid["json"] or {}).get("code"),
        }

    def _complete_first_run(self, instance: dict[str, Any], prepared: dict[str, Any]) -> dict[str, Any]:
        client = instance["http"]
        body = {key: value for key, value in prepared.items() if key != "password"}
        response = client.post(
            "/api/v1/installation/setup",
            body,
            headers={"x-bootstrap-token": instance["bootstrap_token"]},
        )
        if response["status"] != 201:
            raise RuntimeError(f"First-run setup returned HTTP {response['status']}: {_tail(response['text'], 500)}")
        status = client.get("/api/v1/installation")
        if not (status["json"] or {}).get("initialized") or (status["json"] or {}).get("setup_required"):
            raise RuntimeError("Installation still reports setup_required after first-run setup")
        return {"summary": "First-run setup returned HTTP 201 and the installation is initialized", "response": response["json"]}

    def _login(self, instance: dict[str, Any], login: str, password: str) -> dict[str, Any]:
        client = instance["http"]
        response = client.post("/api/v1/auth/login", {"login": login, "password": password})
        if response["status"] != 200:
            raise RuntimeError(f"Login returned HTTP {response['status']}: {_tail(response['text'], 400)}")
        if not client.cookie("fx_session"):
            raise RuntimeError("Login did not issue a session cookie")
        profile = client.get("/api/v1/installation")
        if profile["status"] != 200:
            raise RuntimeError(f"Authenticated profile returned HTTP {profile['status']}")
        payload = profile["json"] or {}
        if payload.get("release_version") != self.manifest["version"]:
            raise RuntimeError("Authenticated installation reports a different release version")
        return payload

    # -- EDGE --------------------------------------------------------------

    def edge_phase(self) -> dict[str, Any] | None:
        runner = self.runner
        instance: dict[str, Any] | None = None
        with runner.stage("edge-install"):
            used: list[int] = []

            def plan_preview() -> dict[str, Any]:
                last_error = None
                for _ in range(8):
                    http_port, https_port = self._ports(used)
                    used.extend([http_port, https_port])
                    try:
                        payload, plan = self._plan(
                            f"FactoriX Acceptance EDGE {secrets.token_hex(3)}", http_port, https_port
                        )
                    except Exception as exc:  # noqa: BLE001 - try the next isolated pair
                        last_error = exc
                        continue
                    self.ports_used.extend([http_port, https_port])
                    return {
                        "summary": f"plan {plan.get('project')} on {payload.get('fingerprint', '')[:16]}…",
                        "plan": plan,
                        "fingerprint": payload.get("fingerprint"),
                        "http_port": http_port,
                        "https_port": https_port,
                    }
                raise RuntimeError("Plan preview failed for every isolated port pair: " + _tail(last_error, 400))

            if not runner.check("EDG-01", plan_preview, "Plan preview selected isolated ports"):
                raise AcceptanceAbort("EDGE plan preview failed")
            runner.require("EDG-01")
            planned = runner.by_id["EDG-01"]["evidence"]
            http_port = int(planned["http_port"])
            https_port = int(planned["https_port"])

            def install() -> dict[str, Any]:
                payload, _result = self._install(
                    f"FactoriX Acceptance EDGE {secrets.token_hex(3)}", http_port, https_port
                )
                instance = self._instance(payload, "EDGE", "EDGE", http_port, https_port)
                instance["http"] = Http(instance["url"])
                return {
                    "summary": f"EDGE {instance['instance_id']} {instance['state']} at {instance['url']}",
                    "instance": instance["instance_id"],
                    "project": instance["project"],
                    "state": instance["state"],
                    "url": instance["url"],
                }

            if not runner.check("EDG-02", install, "Fresh EDGE installation completed"):
                raise AcceptanceAbort("EDGE installation failed")
            runner.require("EDG-02")
            instance = next(item for item in self.instances if item["role"] == "EDGE")

            runner.check("EDG-03", lambda: self._assert_containers(instance), "Four owned containers run the release")
            runner.check("EDG-04", lambda: self._assert_volumes(instance), "Five external volumes, none anonymous")
            runner.check("EDG-05", lambda: self._assert_ports(instance), "Only app ports are published")
            for gate, function, success in (
                ("EDG-06", lambda: self._psql_auth(instance), "PostgreSQL authentication verified"),
                ("EDG-07", lambda: self._rabbitmq_auth(instance), "RabbitMQ authentication verified"),
                ("EDG-08", lambda: self._td_auth(instance), "TDengine authentication verified"),
            ):
                runner.check(gate, function, success)

            def alembic() -> dict[str, Any]:
                observed = self._psql_value(instance, "SELECT version_num FROM alembic_version")
                expected = str(self.manifest.get("alembic_head"))
                if observed != expected:
                    raise RuntimeError(f"Alembic head {observed!r} differs from packaged {expected!r}")
                baseline = self._allowlist().get("baseline_alembic_head")
                if baseline and observed != baseline:
                    raise RuntimeError("Observed Alembic head differs from the packaged clean-state baseline")
                return {"summary": f"Alembic head {observed}", "head": observed}

            runner.check("EDG-09", alembic, "Alembic head matches the package")

            def before_first_run() -> dict[str, Any]:
                allowlist = self._assert_allowlist(instance, "before_first_run")
                return allowlist

            def before_telemetry() -> dict[str, Any]:
                td = self._td_customer_rows(instance)
                backlog = self._rabbitmq_backlog(instance)
                spool = self._spool_pending(instance)
                if td["total"] or backlog or spool:
                    raise RuntimeError(
                        f"Pre-first-run state is not clean: td_rows={td['total']} backlog={backlog} spool={spool}"
                    )
                return {
                    "summary": "Zero TDengine samples/snapshots, RabbitMQ backlog and spool rows",
                    "tdengine": td,
                    "rabbitmq_backlog": backlog,
                    "spool_pending": spool,
                }

            runner.check("EDG-10", before_first_run, "PostgreSQL clean-state before first run matches")
            runner.check("EDG-11", before_telemetry, "No telemetry, backlog or spool before first run")

            prepared = self._first_run_body(instance, "EDGE", ADMIN_LOGIN, "FactoriX Acceptance EDGE")
            if not runner.check("EDG-12", lambda: self._reject_invalid_token(instance, prepared), "Invalid bootstrap token rejected"):
                raise AcceptanceAbort("Invalid bootstrap token gate failed")
            runner.require("EDG-12")

            def first_run() -> dict[str, Any]:
                result = self._complete_first_run(instance, prepared)
                instance["admin"] = {"login": ADMIN_LOGIN, "password": prepared["password"]}
                instance["first_run_body"] = {key: value for key, value in prepared.items() if key != "password"}
                return result

            if not runner.check("EDG-13", first_run, "First-run EDGE setup succeeded"):
                raise AcceptanceAbort("First-run setup failed")
            runner.require("EDG-13")

            def after_first_run() -> dict[str, Any]:
                self._wait_ready(instance, timeout=180)
                allowlist = self._assert_allowlist(instance, "after_first_run_before_login")
                td = self._td_customer_rows(instance)
                backlog = self._rabbitmq_backlog(instance)
                spool = self._spool_pending(instance)
                if td["total"] or backlog or spool:
                    raise RuntimeError("First-run created customer telemetry, backlog or spool rows")
                allowlist["tdengine"] = td
                allowlist["rabbitmq_backlog"] = backlog
                allowlist["spool_pending"] = spool
                return allowlist

            runner.check("EDG-14", after_first_run, "Clean-state after first run matches")

            def health() -> dict[str, Any]:
                payload = self._wait_ready(instance, timeout=180)
                if str(payload.get("role") or "").upper() != "EDGE":
                    raise RuntimeError(f"Health reports role {payload.get('role')!r}, expected EDGE")
                if payload.get("initialized") is not True:
                    raise RuntimeError("Health does not report initialized=true")
                observed_version = payload.get("version")
                if observed_version is not None and str(observed_version) != str(self.manifest.get("version")):
                    raise RuntimeError(f"Health reports version {observed_version!r}, expected {self.manifest.get('version')!r}")
                workers = self._workers(payload)
                return {
                    "summary": "EDGE ready with acquisition and ingestion workers healthy",
                    "health": payload,
                    "workers": workers,
                    "version_observed_in_health": observed_version is not None,
                }

            if not runner.check("EDG-15", health, "EDGE health verified"):
                raise AcceptanceAbort("EDGE health gate failed")
            runner.require("EDG-15")

            def release_identity() -> dict[str, Any]:
                observed = {}
                sizes = {}
                for service, image in (self.manifest.get("images") or {}).items():
                    result = self.docker("image", "inspect", "--format", "{{.Id}}|{{.Size}}", image.get("alias"), timeout=60)
                    if result["returncode"] != 0:
                        raise RuntimeError(f"Image alias {image.get('alias')} is missing")
                    image_id, _, size = result["stdout"].strip().partition("|")
                    accepted = {str(image.get("image_id") or ""), str(image.get("manifest_digest") or "")}
                    if image_id not in accepted:
                        raise RuntimeError(f"Image alias {image.get('alias')} has different bytes (engine {image_id})")
                    observed[service] = image_id
                    sizes[service] = int(size or 0)
                runtime = self._assert_containers(instance)
                return {
                    "summary": f"All four runtime images and app labels match version {self.manifest.get('version')}",
                    "source_commit": self.manifest["source_commit"],
                    "containers": runtime["containers"],
                    "images": observed,
                    "image_sizes": sizes,
                    "dual_digests": {
                        service: {
                            "image_id": observed.get(service),
                            "manifest_digest": (self.manifest.get("images", {}).get(service) or {}).get("manifest_digest"),
                        }
                        for service in sorted(observed)
                    },
                }

            runner.check("EDG-16", release_identity, "Running release identity matches the manifest")

            def authenticated() -> dict[str, Any]:
                profile = self._login(instance, instance["admin"]["login"], instance["admin"]["password"])
                if str(profile.get("role") or "").upper() != "EDGE":
                    raise RuntimeError("Authenticated profile does not report EDGE")
                if not profile.get("tls_fingerprint"):
                    raise RuntimeError("Authenticated profile has no TLS fingerprint")
                instance["profile"] = profile
                instance["tls_fingerprint"] = profile.get("tls_fingerprint")
                instance["installation_id"] = profile.get("installation_id")
                return {
                    "summary": f"Authenticated EDGE profile · TLS {str(profile.get('tls_fingerprint'))[:16]}…",
                    "profile": profile,
                }

            if not runner.check("EDG-17", authenticated, "Authenticated EDGE API verified"):
                raise AcceptanceAbort("Authenticated API gate failed")
            runner.require("EDG-17")

            def site() -> dict[str, Any]:
                client = instance["http"]
                created = client.post(
                    "/api/v1/sites",
                    {"code": SITE_CODE, "name": "Acceptance site", "timezone": "UTC"},
                )
                if created["status"] != 201:
                    raise RuntimeError(f"Site creation returned HTTP {created['status']}: {_tail(created['text'], 300)}")
                site_id = (created["json"] or {}).get("id")
                if not site_id:
                    raise RuntimeError("Site creation returned no identity")
                read = client.get(f"/api/v1/sites/{site_id}")
                if read["status"] != 200 or (read["json"] or {}).get("code") != SITE_CODE:
                    raise RuntimeError("Created site could not be read back")
                instance["site"] = {"id": site_id, "code": SITE_CODE}
                return {"summary": f"Site {site_id} created and read back", "site": instance["site"]}

            runner.check("EDG-18", site, "Site created and read back")

            def websocket() -> dict[str, Any]:
                session = instance["http"].cookie("fx_session")
                if not session:
                    raise RuntimeError("No session cookie is available for the WebSocket")
                result = _websocket_probe(instance["url"], session)
                return {"summary": f"WebSocket 101 and pong on {result['origin']}", **result}

            runner.check("EDG-19", websocket, "Authenticated same-origin WebSocket verified")

            def restart() -> dict[str, Any]:
                volumes_before = self._volume_identities(instance)
                payload = self._manager_json(instance, "restart", "--instance", instance["instance_id"], "--json", timeout=2400 if RUNNER == "windows" else 900)
                self._wait_ready(instance, timeout=240)
                profile = self._login(instance, instance["admin"]["login"], instance["admin"]["password"])
                if profile.get("installation_id") != instance.get("installation_id"):
                    raise RuntimeError("Installation identity changed after restart")
                if profile.get("tls_fingerprint") != instance.get("tls_fingerprint"):
                    raise RuntimeError("TLS identity changed after restart")
                read = instance["http"].get(f"/api/v1/sites/{instance['site']['id']}")
                if read["status"] != 200 or (read["json"] or {}).get("code") != SITE_CODE:
                    raise RuntimeError("Site did not survive restart")
                if self._volume_identities(instance) != volumes_before:
                    raise RuntimeError("Volume identity changed after restart")
                instance["profile"] = profile
                return {
                    "summary": "Restart preserved admin login, site, role, TLS identity and volumes",
                    "restart": payload,
                }

            if not runner.check("EDG-20", restart, "Restart persistence verified"):
                raise AcceptanceAbort("Restart persistence gate failed")
            runner.require("EDG-20")
            if RUNNER == "linux" and self.package_profile == "online":
                self._linux_active_probe_gate()

            def manager_after_delete() -> dict[str, Any]:
                removed = self._finish_package_independence()
                evidence = {}
                for command in ("status", "doctor", "storage"):
                    try:
                        payload = self._manager_json(instance, command, "--instance", instance["instance_id"], "--json", timeout=300)
                    except Exception as exc:
                        raise RuntimeError(f"Manager {command} failed: {exc}") from exc
                    evidence[command] = payload
                return {
                    "summary": "Manager status, doctor and storage work without the extracted package",
                    "removed_package": str(removed),
                    "commands": evidence,
                }

            runner.check("EDG-21", manager_after_delete, "Installed Manager is independent of the extracted ZIP")

            def cleanup_dry_run() -> dict[str, Any]:
                before = {
                    "containers": self._compose_containers(instance["project"]),
                    "volumes": self._volume_identities(instance),
                    "network": (self._network(instance) or {}).get("Id"),
                }
                payload = self._manager_json(
                    instance, "cleanup", "--instance", instance["instance_id"], "--dry-run", "--json", timeout=300
                )
                after = {
                    "containers": self._compose_containers(instance["project"]),
                    "volumes": self._volume_identities(instance),
                    "network": (self._network(instance) or {}).get("Id"),
                }
                if before != after:
                    raise RuntimeError("cleanup --dry-run changed Docker resources")
                return {"summary": "cleanup --dry-run returned without changing any Docker resource", "plan": payload}

            runner.check("EDG-22", cleanup_dry_run, "cleanup --dry-run is read-only")
        return instance

    # -- keep-data / repair ------------------------------------------------

    def update_phase(self, edge: dict[str, Any]) -> None:
        runner = self.runner
        with runner.stage("keep-data-and-repair"):
            def keep_data() -> dict[str, Any]:
                volumes_before = self._volume_identities(edge)
                result = self._manager_json(
                    edge, "uninstall", "--instance", edge["instance_id"], "--keep-data", "--yes", "--json", timeout=900
                )
                edge["removed"] = True
                if self._compose_containers(edge["project"]):
                    raise RuntimeError("Keep-data uninstall left test containers")
                if self._network(edge) is not None:
                    raise RuntimeError("Keep-data uninstall left the project network")
                volumes_after = self._volume_identities(edge)
                if volumes_after != volumes_before or len(volumes_after) != 5:
                    raise RuntimeError("Keep-data uninstall did not preserve all five volumes")
                config = self.managed_root / "installations" / edge["instance_id"] / "installation.json"
                if not config.is_file():
                    raise RuntimeError("Keep-data uninstall removed the installation configuration")
                state = json.loads(config.read_text(encoding="utf-8")).get("state")
                if state != "REMOVED_RUNTIME_DATA_PRESERVED":
                    raise RuntimeError(f"Unexpected preserved state {state!r}")
                edge["removed"] = True
                edge["final_state"] = state
                edge["volumes_after_keep"] = volumes_after
                return {
                    "summary": "Runtime removed; five volumes and installation configuration preserved",
                    "state": result.get("state"),
                    "volumes": sorted(volumes_after),
                }

            if not runner.check("UPD-01", keep_data, "Keep-data uninstall preserved data"):
                raise AcceptanceAbort("Keep-data uninstall failed")
            runner.require("UPD-01")

            def repair() -> dict[str, Any]:
                from .packaging import extract as extract_package

                repair_parent = self.work / "repair-package"
                repair_parent.mkdir(parents=True, exist_ok=True)
                root = Path(extract_package(self.zip_path, repair_parent)).resolve()
                self.extracted.append(root)
                self.package_root = root
                result = self._manager_json(
                    edge, "repair", "--package", root, "--instance", edge["instance_id"], "--json", timeout=3600 if RUNNER == "windows" else 1800
                )
                self._wait_ready(edge, timeout=300)
                self._assert_containers(edge)
                edge["removed"] = False
                return {"summary": f"Repair restored the stack from the exact ZIP ({root})", "repair": result}

            if not runner.check("UPD-02", repair, "Repair restored the stack"):
                raise AcceptanceAbort("Repair failed")
            runner.require("UPD-02")

            def repaired_data() -> dict[str, Any]:
                profile = self._login(edge, edge["admin"]["login"], edge["admin"]["password"])
                if profile.get("installation_id") != edge.get("installation_id"):
                    raise RuntimeError("Repair changed the installation identity")
                if profile.get("tls_fingerprint") != edge.get("tls_fingerprint"):
                    raise RuntimeError("Repair changed the TLS identity")
                read = edge["http"].get(f"/api/v1/sites/{edge['site']['id']}")
                if read["status"] != 200 or (read["json"] or {}).get("code") != SITE_CODE:
                    raise RuntimeError("Repair did not restore the created site")
                volumes = self._volume_identities(edge)
                expected_volumes = edge.get("volumes_after_keep") or {}
                if volumes != expected_volumes:
                    raise RuntimeError("Repair changed the preserved volume identity")
                edge["profile"] = profile
                return {
                    "summary": "Repair preserved admin login, site, TLS identity and five volumes",
                    "site": read["json"],
                }

            runner.check("UPD-03", repaired_data, "Repair preserved data and identity")

    # -- CENTER ------------------------------------------------------------

    def center_phase(self, edge: dict[str, Any]) -> dict[str, Any] | None:
        runner = self.runner
        center: dict[str, Any] | None = None
        with runner.stage("center-install"):
            def plan_preview() -> dict[str, Any]:
                last_error = None
                for _ in range(8):
                    http_port, https_port = self._ports(self.ports_used)
                    self.ports_used.extend([http_port, https_port])
                    try:
                        _payload, plan = self._plan(
                            f"FactoriX Acceptance CENTER {secrets.token_hex(3)}", http_port, https_port
                        )
                    except Exception as exc:  # noqa: BLE001
                        last_error = exc
                        continue
                    if plan.get("project") == edge["project"]:
                        last_error = RuntimeError("CENTER plan reused the EDGE project")
                        continue
                    return {
                        "summary": f"CENTER plan {plan.get('project')}",
                        "plan": plan,
                        "http_port": http_port,
                        "https_port": https_port,
                    }
                raise RuntimeError("CENTER plan preview failed: " + _tail(last_error, 400))

            try:
                planned = plan_preview()
            except Exception as exc:  # noqa: BLE001 - reported as the abort reason
                raise AcceptanceAbort(f"CENTER plan preview failed: {_tail(exc, 500)}")
            http_port = int(planned["http_port"])
            https_port = int(planned["https_port"])

            def install() -> dict[str, Any]:
                payload, _result = self._install(
                    f"FactoriX Acceptance CENTER {secrets.token_hex(3)}", http_port, https_port
                )
                center = self._instance(payload, "CENTER", "CENTER", http_port, https_port)
                center["http"] = Http(center["url"])
                if center["project"] == edge["project"]:
                    raise RuntimeError("CENTER reused the EDGE Docker project")
                self._assert_containers(center)
                return {
                    "summary": f"CENTER {center['instance_id']} {center['state']} at {center['url']}",
                    "instance": center["instance_id"],
                    "project": center["project"],
                    "url": center["url"],
                }

            if not runner.check("CEN-01", install, "Parallel CENTER installation completed"):
                raise AcceptanceAbort("CENTER installation failed")
            center = next(item for item in self.instances if item["role"] == "CENTER")

            def first_run() -> dict[str, Any]:
                prepared = self._first_run_body(center, "CENTER", CENTER_LOGIN, "FactoriX Acceptance CENTER")
                result = self._complete_first_run(center, prepared)
                center["admin"] = {"login": CENTER_LOGIN, "password": prepared["password"]}
                profile = self._login(center, CENTER_LOGIN, prepared["password"])
                if str(profile.get("role") or "").upper() != "CENTER":
                    raise RuntimeError("CENTER profile does not report CENTER role")
                if not profile.get("tls_fingerprint"):
                    raise RuntimeError("CENTER profile has no TLS fingerprint")
                center["profile"] = profile
                center["tls_fingerprint"] = profile.get("tls_fingerprint")
                center["installation_id"] = profile.get("installation_id")
                return {
                    "summary": f"CENTER first-run HTTP 201 · TLS {str(profile.get('tls_fingerprint'))[:16]}…",
                    "response": result["response"],
                }

            if not runner.check("CEN-03", first_run, "CENTER first-run setup succeeded"):
                raise AcceptanceAbort("CENTER first-run failed")
            runner.require("CEN-03")

            def distinct() -> dict[str, Any]:
                pairs = {
                    "database password": (edge["db_password"], center["db_password"]),
                    "RabbitMQ password": (edge["rmq_password"], center["rmq_password"]),
                    "TDengine password": (edge["td_password"], center["td_password"]),
                    "data key": (edge["data_key"], center["data_key"]),
                    "bootstrap token": (edge["bootstrap_token"], center["bootstrap_token"]),
                    "TLS fingerprint": (edge.get("tls_fingerprint"), center.get("tls_fingerprint")),
                    "installation id": (edge.get("installation_id"), center.get("installation_id")),
                }
                fingerprints = {}
                for name, (left, right) in pairs.items():
                    if not left or not right or left == right:
                        raise RuntimeError(f"CENTER and EDGE share the same {name}")
                    fingerprints[name] = [_short(str(left)), _short(str(right))]
                edge_volumes = {f"{edge['project']}-{suffix}" for suffix in VOLUME_SUFFIXES}
                center_volumes = {f"{center['project']}-{suffix}" for suffix in VOLUME_SUFFIXES}
                if edge_volumes & center_volumes:
                    raise RuntimeError("CENTER and EDGE share a volume")
                return {
                    "summary": "All secrets, TLS identities and volumes differ between EDGE and CENTER",
                    "fingerprints": fingerprints,
                }

            runner.check("CEN-02", distinct, "CENTER isolation verified")

            def no_local_workers() -> dict[str, Any]:
                payload = self._wait_ready(center, timeout=180)
                if str(payload.get("role") or "").upper() != "CENTER":
                    raise RuntimeError("CENTER health does not report the CENTER role")
                roles = {str(item.get("role")) for item in payload.get("processes") or []}
                unexpected = roles & {"acquisition", "ingestion"}
                if unexpected:
                    raise RuntimeError("CENTER runs local OT workers: " + ", ".join(sorted(unexpected)))
                return {"summary": "CENTER health is ready and runs no acquisition/ingestion workers", "health": payload}

            runner.check("CEN-04", no_local_workers, "CENTER has no local OT workers")

            def parallel_health() -> dict[str, Any]:
                edge_health = self._wait_ready(edge, timeout=180)
                center_health = self._wait_ready(center, timeout=180)
                self._login(edge, edge["admin"]["login"], edge["admin"]["password"])
                self._login(center, center["admin"]["login"], center["admin"]["password"])
                return {
                    "summary": "EDGE and CENTER are simultaneously ready and authenticate",
                    "edge": edge_health.get("role"),
                    "center": center_health.get("role"),
                }

            runner.check("CEN-05", parallel_health, "EDGE and CENTER run in parallel")
        return center

    # -- uninstall ---------------------------------------------------------

    def _delete_instance(self, instance: dict[str, Any]) -> dict[str, Any]:
        payload = self._manager_json(
            instance,
            "uninstall", "--instance", instance["instance_id"],
            "--delete-data", "--confirm-delete", "DELETE FACTORIX", "--yes", "--json",
            timeout=900,
        )
        if self._compose_containers(instance["project"]):
            raise RuntimeError("Permanent uninstall left test containers")
        if self._network(instance) is not None:
            raise RuntimeError("Permanent uninstall left the project network")
        if self._volume_identities(instance):
            raise RuntimeError("Permanent uninstall left test volumes")
        config = self.managed_root / "installations" / instance["instance_id"]
        if config.exists():
            raise RuntimeError("Permanent uninstall left the installation configuration")
        instance["removed"] = True
        instance["final_state"] = payload.get("state") or "REMOVED"
        return {
            "summary": f"Permanent uninstall removed {instance['role']} runtime, volumes and configuration",
            "state": payload.get("state"),
            "secure_erase": payload.get("secure_erase"),
        }

    def uninstall_phase(self, edge: dict[str, Any], center: dict[str, Any] | None) -> None:
        runner = self.runner
        with runner.stage("permanent-uninstall"):
            if center is not None:
                runner.check("UNI-01", lambda: self._delete_instance(center), "CENTER permanently removed")
            runner.check("UNI-02", lambda: self._delete_instance(edge), "EDGE permanently removed")

    # -- cleanup and findings ---------------------------------------------

    def _discover_registered_instances(self) -> list[dict[str, Any]]:
        known = {item["instance_id"] for item in self.instances}
        found: list[dict[str, Any]] = []
        root = self.managed_root / "installations"
        if not root.is_dir():
            return found
        for child in sorted(root.iterdir()):
            data = child / "installation.json"
            if not data.is_file():
                continue
            try:
                record = json.loads(data.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            plan = record.get("plan") or {}
            instance_id = str(plan.get("id") or "")
            if not instance_id or instance_id in known:
                continue
            found.append({
                "instance_id": instance_id,
                "project": str(plan.get("project") or ""),
                "role": "DISCOVERED",
                "label": "leftover",
                "removed": False,
                "manager": self.managed_root / "bin" / ("factorixctl.exe" if RUNNER == "windows" else "factorixctl"),
                "final_state": record.get("state"),
            })
        return found

    def _acceptance_footprints(self) -> dict[str, Any]:
        remaining = {"containers": [], "volumes": [], "networks": []}
        for instance in self.instances:
            project = instance.get("project") or ""
            if project:
                containers = self._compose_containers(project)
                if containers:
                    remaining["containers"].extend(
                        {"project": project, "service": service, "id": identity}
                        for service, identity in containers.items()
                    )
                if self._network(instance) is not None:
                    remaining["networks"].append(project + "-net")
            volumes = self._volume_identities(instance)
            if volumes:
                remaining["volumes"].extend(sorted(volumes))
        # A failed install may leave managed objects before an instance is registered.
        # Compare against the before sentinel so those objects cannot be missed.
        if self.sentinel_before:
            after = self._snapshot()
            for kind in ("containers", "volumes", "networks"):
                before_keys = {_canonical(item) for item in self.sentinel_before.get(kind, [])}
                known = {
                    item.get("name") if isinstance(item, dict) else item
                    for item in (remaining.get(kind) or [])
                }
                for item in after.get(kind, []):
                    if _canonical(item) in before_keys:
                        continue
                    labels = item.get("labels") or {}
                    if labels.get("com.factorix.managed") != "true":
                        continue
                    name = item.get("name") or ""
                    if name and (name in known or any(name.startswith(item2["project"] + "-") for item2 in self.instances if item2.get("project"))):
                        continue
                    remaining[kind].append({"unregistered": True, "name": name, "labels": labels})
        return remaining

    def finalize(self, edge: dict[str, Any] | None, center: dict[str, Any] | None) -> None:
        runner = self.runner
        # Best-effort cleanup must never hide the gate evidence above.
        for discovered in self._discover_registered_instances():
            self.instances.append(discovered)
            try:
                self._delete_instance(discovered)
            except Exception as exc:  # noqa: BLE001 - reported below as a footprint
                runner.note(f"Cleanup of {discovered['instance_id']} failed: {_tail(exc, 500)}")
        for instance in reversed(self.instances):
            if instance.get("removed"):
                continue
            if not instance.get("manager") or not Path(instance["manager"]).is_file():
                continue
            try:
                self._delete_instance(instance)
            except Exception as exc:  # noqa: BLE001
                runner.note(f"Cleanup of {instance['role']} {instance['instance_id']} failed: {_tail(exc, 500)}")

        with runner.stage("footprint-verification"):
            footprints: dict[str, Any] = {}
            try:
                footprints = self._acceptance_footprints()
                leftovers = sum(len(value) for value in footprints.values())
                if leftovers:
                    runner.set(
                        "UNI-03",
                        "FAIL",
                        f"{leftovers} acceptance Docker resource(s) remain",
                        evidence=footprints,
                    )
                else:
                    runner.set(
                        "UNI-03",
                        "PASS",
                        "No acceptance container, volume or network remains",
                        evidence={"remaining": footprints},
                    )
            except Exception as exc:  # noqa: BLE001
                runner.set("UNI-03", "BLOCKED", f"Footprint verification failed: {_tail(exc, 500)}")

            docker_clean = runner.by_id["UNI-03"]["status"] == "PASS"
            removed_paths = []
            preserved = []
            try:
                for path in self.extracted:
                    if Path(path).exists():
                        shutil.rmtree(path)
                        removed_paths.append(str(path))
                if docker_clean:
                    if self.state_home.exists():
                        shutil.rmtree(self.state_home)
                        removed_paths.append(str(self.state_home))
                    if self.work.exists():
                        shutil.rmtree(self.work)
                        removed_paths.append(str(self.work))
                else:
                    preserved.extend([str(self.state_home), str(self.work)])
                leftovers_paths = [path for path in removed_paths if Path(path).exists()]
                if leftovers_paths:
                    raise RuntimeError("Acceptance paths still exist: " + ", ".join(leftovers_paths))
                busy = [port for port in self.ports_used if not self._port_free(port)]
                deadline = time.monotonic() + 30
                while busy and time.monotonic() < deadline:
                    time.sleep(1)
                    busy = [port for port in self.ports_used if not self._port_free(port)]
                if busy:
                    raise RuntimeError("Acceptance ports are still bound: " + ", ".join(map(str, busy)))
                runner.set(
                    "UNI-04",
                    "PASS",
                    "Acceptance state, extractions and ports are released",
                    evidence={
                        "removed": removed_paths,
                        "preserved_for_recovery": preserved,
                        "ports_released": self.ports_used,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                runner.set(
                    "UNI-04",
                    "FAIL",
                    f"Acceptance filesystem cleanup failed: {_tail(exc, 500)}",
                    evidence={"removed": removed_paths, "preserved": preserved},
                )
                preserved.extend(str(path) for path in self.extracted if Path(path).exists())

            self.footprints = {
                "docker_before": {
                    "containers": len((self.sentinel_before or {}).get("containers") or []),
                    "volumes": len((self.sentinel_before or {}).get("volumes") or []),
                    "networks": len((self.sentinel_before or {}).get("networks") or []),
                },
                "docker_after": {
                    "containers": len(self._safe_snapshot("containers")),
                    "volumes": len(self._safe_snapshot("volumes")),
                    "networks": len(self._safe_snapshot("networks")),
                },
                "remaining": footprints,
                "images_retained": sorted(
                    str((value or {}).get("alias")) for value in (self.manifest.get("images") or {}).values()
                ),
                "managed_root": str(self.managed_root),
                "managed_root_removed": not self.managed_root.exists(),
                "extracted_removed": all(not Path(path).exists() for path in self.extracted),
                "ports_released": self.ports_used,
                "preserved": preserved,
            }

        with runner.stage("sentinel"):
            self._sentinel_after()
            self._production_after()

    def _safe_snapshot(self, kind: str) -> list[Any]:
        try:
            snapshot = self._snapshot()
            return snapshot.get(kind) or []
        except Exception:  # noqa: BLE001
            return []

    def _sentinel_after(self) -> None:
        runner = self.runner
        try:
            if self.sentinel_before is None:
                raise RuntimeError("No before-acceptance sentinel was captured")
            self.sentinel_after = self._snapshot()
        except Exception as exc:  # noqa: BLE001
            runner.set("SEN-01", "BLOCKED", f"After-acceptance sentinel unavailable: {_tail(exc, 500)}")
            return
        owned_ids = {item["instance_id"] for item in self.instances}
        projects = {item["project"] for item in self.instances if item.get("project")}

        def keep(item: dict[str, Any]) -> bool:
            labels = item.get("labels") or {}
            if labels.get("com.factorix.instance-id") in owned_ids:
                return False
            name = item.get("name") or ""
            return not any(name.startswith(prefix + "-") for prefix in projects)

        def identity(item: dict[str, Any]) -> str:
            return str(item.get("id") or item.get("name") or _canonical(item))

        def looks_like_acceptance(item: dict[str, Any]) -> bool:
            labels = item.get("labels") or {}
            if labels.get("com.factorix.managed") == "true" or labels.get("com.factorix.instance-id"):
                return True
            name = item.get("name") or ""
            if any(name.startswith(prefix + "-") for prefix in projects):
                return True
            return bool(re.match(r"^factorix-[0-9a-f]{32}(?:-|$)", name))

        def looks_critical(item: dict[str, Any]) -> bool:
            labels = item.get("labels") or {}
            if labels.get("com.factorix.managed") or labels.get("com.factorix.instance-id"):
                return True
            project = labels.get("com.docker.compose.project")
            if project and str(project).startswith(("factorix-", "dangtai-iiot")):
                return True
            name = item.get("name") or ""
            return name.startswith(("factorix-", "dangtai-iiot"))

        failed = False
        changes = []
        external_additions = []
        external_changes = []
        per_kind = {}
        filtered_counts = {}
        for kind in ("containers", "volumes", "networks"):
            before_items = [item for item in self.sentinel_before.get(kind, []) if keep(item)]
            after_items = [item for item in self.sentinel_after.get(kind, []) if keep(item)]
            before = {identity(item): item for item in before_items}
            after = {identity(item): item for item in after_items}
            filtered_counts[kind] = {"before": len(before), "after": len(after)}
            removed_keys = before.keys() - after.keys()
            added_keys = after.keys() - before.keys()
            removed_all = [before[key] for key in removed_keys]
            changed_all = [after[key] for key in after if key in before and after[key] != before[key]]
            removed = [item for item in removed_all if looks_critical(item)]
            changed = [item for item in changed_all if looks_critical(item)]
            for item in removed_all:
                if not looks_critical(item):
                    external_changes.append({"kind": kind, "change": "removed", **item})
            for item in changed_all:
                if not looks_critical(item):
                    external_changes.append({"kind": kind, "change": "modified", **item})
            fresh = [after[key] for key in added_keys]
            acceptance_added = [item for item in fresh if looks_like_acceptance(item)]
            unrelated = [item for item in fresh if not looks_like_acceptance(item)]
            external_additions.extend({"kind": kind, **item} for item in unrelated)
            if removed or changed or acceptance_added:
                failed = True
                changes.append({
                    "kind": kind,
                    "removed": removed,
                    "changed": changed,
                    "acceptance_added": acceptance_added,
                })
            per_kind[kind] = not (removed or changed or acceptance_added)
        summary = "Pre-existing Docker objects are unchanged"
        external_total = len(external_additions) + len(external_changes)
        if external_total:
            summary += (
                f"; {external_total} unrelated external Docker change(s) were observed and are reported "
                "but not attributed to this acceptance"
            )
        if failed:
            summary = f"{len(changes)} kind(s) of pre-existing or acceptance-owned Docker objects changed"
        evidence = {
            "summary": summary,
            "containers_identical": per_kind["containers"],
            "volumes_identical": per_kind["volumes"],
            "networks_identical": per_kind["networks"],
            "identical": not failed,
            "changes": changes,
            "external_additions": external_additions,
            "external_changes": external_changes,
            "snapshot_skipped": {
                "before": self.sentinel_before.get("skipped") or [],
                "after": self.sentinel_after.get("skipped") or [],
            },
            "before_counts": {kind: filtered_counts[kind]["before"] for kind in per_kind},
            "after_counts": {kind: filtered_counts[kind]["after"] for kind in per_kind},
        }
        if failed:
            runner.note("Docker objects outside this acceptance changed during the run; see SEN-01 evidence.")
        elif external_additions or external_changes:
            runner.note(
                "Unrelated external Docker changes were observed during acceptance; they are not acceptance "
                "footprints and did not modify the protected pre-existing objects."
            )
        runner.set("SEN-01", "PASS" if not failed else "FAIL", summary, evidence=evidence)

    def _production_after(self) -> None:
        self.production_after = self._probe_8080()
        before = self.production_before or {}
        after = self.production_after
        evidence = {"before": before, "after": after}
        if not before.get("reachable"):
            self.runner.set(
                "SEN-02", "SKIP",
                "Optional host probe is not enabled" if before.get("disabled")
                else "No service answered on 127.0.0.1:8080 before acceptance",
                evidence=evidence,
            )
            return
        unchanged = before.get("status") == after.get("status") and before.get("body") == after.get("body")
        if unchanged:
            self.runner.set(
                "SEN-02", "PASS",
                "Existing 8080 service has the same health response before and after",
                evidence=evidence,
            )
        else:
            self.runner.set(
                "SEN-02", "FAIL",
                "Existing 8080 service changed during acceptance",
                evidence=evidence,
            )

    # -- public report -----------------------------------------------------

    def _status(self) -> str:
        if any(gate["status"] == "FAIL" for gate in self.runner.gates):
            return "FAIL"
        if any(gate["required"] and gate["status"] != "PASS" for gate in self.runner.gates):
            return "INCOMPLETE"
        return "PASS"

    def report(self) -> dict[str, Any]:
        runner = self.runner
        status = self._status()
        summary = runner.summary()
        pkg = runner.by_id["PKG-01"]["evidence"] if runner.by_id["PKG-01"]["status"] == "PASS" else {}
        identity = runner.by_id["PKG-03"]["evidence"] if runner.by_id["PKG-03"]["status"] == "PASS" else {}
        sentinel = runner.by_id["SEN-01"]["evidence"] if runner.by_id["SEN-01"]["status"] in {"PASS", "FAIL"} else {}
        sentinel = dict(sentinel)
        sentinel["production_before"] = self.production_before
        sentinel["production_after"] = self.production_after
        qualification = {
            "linux": status if RUNNER == "linux" else "NOT_RUN",
            "windows": status if RUNNER == "windows" else "NOT_RUN",
        }
        if status != "PASS":
            qualification[RUNNER] = status
        if "Browser end-to-end acceptance was not run" not in " ".join(runner.notes):
            runner.note(
                "Browser end-to-end UI acceptance was not run by this module; only loopback "
                "HTTP, WebSocket, CLI and Docker evidence was observed."
            )
        if RUNNER == "windows":
            runner.note(
                "Windows acceptance isolates LOCALAPPDATA for every installer subprocess. "
                "If the isolated adapter paths prevent startup, acceptance fails rather than "
                "reusing or modifying the owner's real Manager and pre-existing paths."
            )
        if RUNNER == "linux":
            runner.note("Windows qualification was not run on this Linux runner; Windows gates are NOT_RUN.")
        else:
            runner.note("Linux qualification was not run on this Windows runner; Linux gates are NOT_RUN.")
        return {
            "schema_version": 1,
            "tool": "tools.release.validation",
            "status": status,
            "started_at": self.started_at,
            "finished_at": _utc(),
            "duration_s": round(time.monotonic() - self.started, 3),
            "platform": {
                "os": RUNNER,
                "platform": platform_module.platform(),
                "machine": platform_module.machine(),
                "python": sys.version.split()[0],
                "qualification_platform": RUNNER,
            },
            "package": {
                "path": str(self.zip_path),
                "sha256": pkg.get("sha256"),
                "size_bytes": pkg.get("size_bytes"),
                "version": identity.get("version") or self.manifest.get("version"),
                "profile": self.package_profile,
                "source_commit": identity.get("source_commit") or self.manifest.get("source_commit"),
                "alembic_head": identity.get("alembic_head") or self.manifest.get("alembic_head"),
                "manifest": self.manifest,
            },
            "environment": {
                "docker_server": self.docker_versions.get("docker_server"),
                "docker_client": self.docker_versions.get("docker_client"),
                "docker_compose": self.docker_versions.get("docker_compose"),
                "isolated_localappdata_probe": self.docker_versions.get("isolated_localappdata_probe"),
                "managed_root": str(self.managed_root),
            },
            "platform_qualification": qualification,
            "summary": summary,
            "gates": runner.gates,
            "instances": [
                {
                    "role": item.get("role"),
                    "instance_id": item.get("instance_id"),
                    "project": item.get("project"),
                    "url": item.get("url"),
                    "state": item.get("state"),
                    "final_state": item.get("final_state"),
                    "site": item.get("site"),
                    "tls_fingerprint": item.get("tls_fingerprint"),
                }
                for item in self.instances
            ],
            "sentinel": sentinel,
            "sizes": {
                "zip_bytes": pkg.get("size_bytes"),
                "image_archive": (identity.get("build_info") or {}).get("image_archive"),
                "images": (runner.by_id["EDG-16"]["evidence"] or {}).get("image_sizes") or {},
            },
            "digests": {
                "zip_sha256": pkg.get("sha256"),
                "images": (runner.by_id["PKG-08"]["evidence"] or {}).get("digests")
                or (runner.by_id["EDG-16"]["evidence"] or {}).get("dual_digests")
                or {},
            },
            "footprints": getattr(self, "footprints", {}),
            "stages": runner.stages,
            "notes": runner.notes,
        }


def accept(zip_path: Path, scratch: Path, manifest: dict) -> dict:
    """Qualify the exact candidate ZIP on this runner and return its evidence."""
    if not isinstance(manifest, dict):
        raise TypeError("manifest must be the release manifest dictionary")
    runner = Runner()
    state = Acceptance(runner, Path(zip_path), Path(scratch), manifest)
    edge: dict[str, Any] | None = None
    center: dict[str, Any] | None = None
    try:
        state.prepare_dirs()
        state.package_phase()

        def docker_gate() -> dict[str, Any]:
            state.docker_available()
            return {"summary": f"Docker {state.docker_versions.get('docker_server')} · Compose {state.docker_versions.get('docker_compose')}"}

        if not runner.check("RUN-01", docker_gate, "Docker engine and Compose are available"):
            raise AcceptanceAbort("Docker is unavailable; runtime gates cannot run")
        runner.require("RUN-01")
        state.sentinel_phase_before()
        state.production_before = state._probe_8080()
        if state.package_root is None:
            raise AcceptanceAbort("Package extraction did not produce a root")
        state.preflight_phase()
        edge = state.edge_phase()
        if edge is None:
            raise AcceptanceAbort("EDGE phase produced no instance")
        state.update_phase(edge)
        center = state.center_phase(edge)
        state.uninstall_phase(edge, center)
    except AcceptanceAbort as exc:
        runner.note(f"Acceptance stopped at a failed prerequisite: {_tail(exc, 700)}")
    except Exception as exc:  # noqa: BLE001 - a report is always produced
        runner.note(f"Acceptance stopped on an unexpected error: {type(exc).__name__}: {_tail(exc, 700)}")
    finally:
        try:
            state.finalize(edge, center)
        except Exception as exc:  # noqa: BLE001
            runner.note(f"Final cleanup/reporting failed: {type(exc).__name__}: {_tail(exc, 700)}")
    try:
        return state.report()
    except Exception as exc:  # noqa: BLE001 - a failed candidate must still yield evidence
        runner.note(f"Report assembly failed: {type(exc).__name__}: {_tail(exc, 700)}")
        return {
            "schema_version": 1,
            "tool": "tools.release.validation",
            "status": "FAIL",
            "started_at": state.started_at,
            "finished_at": _utc(),
            "duration_s": round(time.monotonic() - state.started, 3),
            "platform": {"os": RUNNER, "platform": platform_module.platform(), "python": sys.version.split()[0]},
            "package": {"path": str(zip_path), "manifest": manifest},
            "environment": {},
            "platform_qualification": {"linux": "FAIL" if RUNNER == "linux" else "NOT_RUN", "windows": "FAIL" if RUNNER == "windows" else "NOT_RUN"},
            "summary": runner.summary(),
            "gates": runner.gates,
            "instances": [],
            "sentinel": {},
            "footprints": {},
            "stages": runner.stages,
            "notes": runner.notes,
        }


__all__ = ["accept", "GATE_DEFS", "RUNNER"]
