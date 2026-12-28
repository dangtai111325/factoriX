"""Disposable RabbitMQ cold same-node-name persistent-backlog recovery drill (G3 component proof only).

Opt in with FACTORIX_RMQ_RECOVERY_DRILL=1 on a host with Docker CLI, the locally pinned
RabbitMQ image and the local Python 3.12/aio-pika dependency cache named by
FACTORIX_RMQ_RECOVERY_DEPS. It never pulls images, never touches production stacks, publishes
no ports and removes only objects carrying its exact test/run labels. This drill does not enable
a production adapter or a complete coordinated backup.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.recovery.archive import ArchiveWriter, utc_now_iso, verify_archive
from tools.recovery.errors import GuardError, ManifestError
from tools.recovery.keys import generate_key_file, load_key_source
from tools.recovery.manifest import require_complete_archive

RMQ_TAR_PATH = "rmq/rabbitmq-data.tar"
MAX_RMQ_TAR_BYTES = 256 * 1024 * 1024
MAX_RMQ_MEMBERS = 50_000
NEGATIVE_TOKEN = "fxrec-test-"
DENY = ("dangtai", "factorix", "fxweb")
TEST_LABEL = "factorix.recovery.test"
RUN_LABEL = "factorix.recovery.run"
PYTHON_CLIENT_IMAGE = "python:3.12-slim-bookworm"
ZERO_BLOCK = b"\0" * 512

# Runs without root, capabilities, Docker socket or broker volumes. The synthetic password is
# supplied through a 0600 env file, never argv. Publisher confirms and durable AMQP messages are
# independent of the management HTTP plugin.
_AMQP_SCRIPT = r'''
import asyncio, hashlib, json, os, sys, time, urllib.parse
import aio_pika
from aio_pika import DeliveryMode, Message
from pamqp.commands import Basic

def fixture(tag, qi, seq):
    uid = f"evt-{tag}-{qi}-{seq}"
    mid = f"mid-{tag}-{qi}-{seq}"
    body = json.dumps({"event_uid": uid, "seq": seq, "tag": tag, "synthetic": True},
                      separators=(",", ":"), sort_keys=True).encode()
    return mid, body, uid

async def main():
    mode = os.environ["AMQP_MODE"]
    host = os.environ["AMQP_HOST"]
    user = urllib.parse.quote(os.environ["AMQP_USER"], safe="")
    password = urllib.parse.quote(os.environ["AMQP_PASSWORD"], safe="")
    tag = os.environ["AMQP_TAG"]
    specs = [(os.environ["AMQP_Q0"], {"x-queue-type": "quorum"}),
             (os.environ["AMQP_Q1"], None)]
    expected_count = int(os.environ["AMQP_EXPECTED_COUNT"])
    url = f"amqp://{user}:{password}@{host}:5672/"
    conn = None
    deadline = time.monotonic() + 120.0
    while True:
        try:
            conn = await asyncio.wait_for(aio_pika.connect(url, timeout=5), timeout=9)
            break
        except Exception as exc:
            name = type(exc).__name__
            if "Authentication" in name or "AccessRefused" in name:
                raise RuntimeError("AMQP authentication failed: " + name)
            if time.monotonic() >= deadline:
                raise RuntimeError("AMQP readiness failed: " + name)
            await asyncio.sleep(1.0)
    try:
        channel = await conn.channel(
            publisher_confirms=True, on_return_raises=True
        )
        result = {"mode": mode}
        if mode == "populate":
            exchange = channel.default_exchange
            confirmed = 0
            for qi, (name, args) in enumerate(specs):
                q = await channel.declare_queue(name, durable=True, arguments=args)
                for seq in range(expected_count):
                    mid, body, uid = fixture(tag, qi, seq)
                    message = Message(body, delivery_mode=DeliveryMode.PERSISTENT,
                                      message_id=mid, content_type="application/json",
                                      headers={"x-event-uid": uid})
                    ack = await exchange.publish(message, routing_key=name,
                                                 mandatory=True, timeout=15)
                    if not isinstance(ack, Basic.Ack):
                        raise RuntimeError("publisher confirmation missing for " + name)
                    confirmed += 1
            counts = {}
            count_deadline = time.monotonic() + 30.0
            while True:
                for name, args in specs:
                    q = await channel.declare_queue(name, durable=True, arguments=args)
                    counts[name] = int(q.declaration_result.message_count)
                if all(counts[name] == expected_count for name, _ in specs):
                    break
                if time.monotonic() >= count_deadline:
                    raise RuntimeError("persistent messages did not become ready")
                await asyncio.sleep(0.5)
            result.update({"confirmed": confirmed, "counts": counts})
        else:
            for name, args in specs:
                await channel.declare_queue(name, passive=True)
            for qi, (name, args) in enumerate(specs):
                q = await channel.declare_queue(name, durable=True, arguments=args)
                count_deadline = time.monotonic() + 45.0
                while int(q.declaration_result.message_count) != expected_count:
                    if time.monotonic() >= count_deadline:
                        raise RuntimeError("restored queue count mismatch for " + name)
                    await asyncio.sleep(0.5)
                    await q.declare(timeout=5)
                if mode != "verify":
                    continue
                restored = []
                for _ in range(expected_count):
                    msg = await q.get(no_ack=False, fail=False, timeout=5)
                    if msg is None:
                        raise RuntimeError("restored queue is missing a message")
                    headers = msg.headers or {}
                    restored.append({
                        "message_id": msg.message_id,
                        "body_sha256": hashlib.sha256(msg.body).hexdigest(),
                        "body_bytes": len(msg.body),
                        "event_uid": str(headers.get("x-event-uid", "")),
                        "content_type": msg.content_type,
                        "delivery_mode": int(msg.delivery_mode) if msg.delivery_mode is not None else 0,
                    })
                    await msg.ack()
                extra = await q.get(no_ack=False, fail=False, timeout=2)
                if extra is not None:
                    await extra.nack(requeue=False)
                    raise RuntimeError("restored queue contains an unexpected extra message")
                result[name] = restored
        print(json.dumps(result, sort_keys=True))
        await channel.close()
    finally:
        if conn is not None:
            await conn.close()

try:
    asyncio.run(main())
except RuntimeError as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(1)
except Exception as exc:
    print(type(exc).__name__, file=sys.stderr)
    sys.exit(1)
'''


def recovery_deps() -> Path:
    """Use a host-local client cache shared by opt-in broker drills."""
    configured = os.environ.get("FACTORIX_RMQ_RECOVERY_DEPS")
    return (Path(configured) if configured else Path.home() / ".cache/factorix/recovery-deps").expanduser().resolve()


def _docker_bin() -> str:
    return os.environ.get("FACTORIX_RECOVERY_DOCKER") or shutil.which("docker") or "docker"


def _run(
    args: list[str], *, input_bytes: bytes | None = None, timeout: float = 60.0
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            [_docker_bin(), *args], input=input_bytes, capture_output=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise AssertionError("docker fixture command timed out") from None
    except OSError as exc:
        raise AssertionError(f"docker command could not run: {type(exc).__name__}") from None


def _ok(
    args: list[str], *, input_bytes: bytes | None = None, timeout: float = 60.0
) -> bytes:
    cp = _run(args, input_bytes=input_bytes, timeout=timeout)
    if cp.returncode != 0:
        raise AssertionError(f"docker fixture command failed with exit {cp.returncode}")
    return cp.stdout


def _validate_synthetic(name: str, prefix: str) -> str:
    if not isinstance(name, str) or not name.startswith(prefix) or any(t in name.lower() for t in DENY):
        raise GuardError("non-synthetic recovery fixture name refused")
    if not all(ch.islower() or ch.isdigit() or ch == "-" for ch in name):
        raise GuardError("synthetic recovery fixture name contains unsafe characters")
    return name


def _validate_run_id(run_id: str) -> None:
    if not isinstance(run_id, str) or not run_id.startswith("fxrecrmq") or not all(
        ch.islower() or ch.isdigit() for ch in run_id
    ):
        raise GuardError("recovery fixture run id is not synthetic")


def _require_owned_labels(labels: object, run_id: str) -> None:
    _validate_run_id(run_id)
    if not isinstance(labels, dict) or labels.get(TEST_LABEL) != "true" or labels.get(RUN_LABEL) != run_id:
        raise GuardError("fixture object is not owned by this recovery drill run")


def _node_from_env(env: object) -> str | None:
    if not isinstance(env, list):
        return None
    values = [line.split("=", 1)[1] for line in env if isinstance(line, str) and line.startswith("RABBITMQ_NODENAME=")]
    return values[0] if len(values) == 1 else None


def validate_rmq_restore_target_guard(
    *,
    source_name: str,
    source_info: dict,
    source_volume: str,
    source_volume_labels: dict,
    target_volume: str,
    target_volume_labels: dict,
    image_id: str,
    node_name: str,
    run_id: str,
    target_empty: bool,
    target_running: bool = False,
    target_node_name: str | None = None,
    target_image_id: str | None = None,
    target_attachments: list[str] | None = None,
    target_labels: dict | None = None,
) -> None:
    """Fail closed before capture/restore; pure proof for negative guard cases."""
    _validate_synthetic(source_name, NEGATIVE_TOKEN)
    _validate_synthetic(source_volume, "fxrec-test-vol-")
    _validate_synthetic(target_volume, "fxrec-test-vol-")
    if source_volume == target_volume:
        raise GuardError("source and target volumes must be distinct")
    _require_owned_labels(source_volume_labels, run_id)
    _require_owned_labels(target_volume_labels, run_id)
    _require_owned_labels(source_info.get("Config", {}).get("Labels"), run_id)
    if target_labels is not None:
        _require_owned_labels(target_labels, run_id)
    if source_info.get("State", {}).get("Running") is not False:
        raise GuardError("source broker must be stopped before capture/restore")
    mounts = source_info.get("Mounts") or []
    if (
        len(mounts) != 1
        or mounts[0].get("Type") != "volume"
        or mounts[0].get("Name") != source_volume
        or mounts[0].get("Destination") != "/var/lib/rabbitmq"
        or mounts[0].get("RW") is not True
    ):
        raise GuardError("source broker must mount only its owned persistent volume at /var/lib/rabbitmq")
    if target_running or target_attachments:
        raise GuardError("target volume/container must be offline and unattached")
    if not target_empty:
        raise GuardError("target volume must be empty before restore")
    if source_info.get("Image") != image_id:
        raise GuardError("source broker image differs from pinned release image")
    if target_image_id is not None and target_image_id != image_id:
        raise GuardError("target broker image differs from pinned release image")
    if _node_from_env(source_info.get("Config", {}).get("Env")) != node_name:
        raise GuardError("source broker node name differs from restore node name")
    if target_node_name is not None and target_node_name != node_name:
        raise GuardError("target broker node name differs from source node name")


def _parse_octal(field: bytes, label: str, *, allow_empty_zero: bool = False) -> int:
    if not field or any(b not in b"01234567 \0" for b in field):
        raise GuardError(f"tar {label} is not a strict octal integer")
    stripped = field.strip(b" \0")
    if not stripped:
        if allow_empty_zero:
            return 0
        raise GuardError(f"tar {label} is empty or out of bounds")
    if len(stripped) > 12:
        raise GuardError(f"tar {label} is empty or out of bounds")
    return int(stripped, 8)


class TarTreeValidator:
    """Bounded streaming validator for a cold RabbitMQ data-volume tar.

    Accepts only canonical regular files/directories beneath an explicit POSIX/GNU ustar tree,
    with exact broker UID/GID, safe modes, unique normalized paths, explicit parents, strict
    headers/checksum and complete end-of-archive padding. Data is skipped in-place, never stored.
    """

    def __init__(
        self, *, expected_uid: int, expected_gid: int, expected_node_name: str,
        max_bytes: int = MAX_RMQ_TAR_BYTES,
    ):
        if expected_uid <= 0 or expected_gid <= 0:
            raise GuardError("expected broker UID/GID must be non-root")
        if (
            not isinstance(expected_node_name, str)
            or not expected_node_name.startswith("rabbit@")
            or not all(ch.islower() or ch.isdigit() or ch == "-" for ch in expected_node_name[7:])
        ):
            raise GuardError("expected broker node name is invalid for this fixture")
        self.expected_uid = expected_uid
        self.expected_gid = expected_gid
        self.expected_node_name = expected_node_name
        self.max_bytes = max_bytes
        self.total_bytes = 0
        self.members = 0
        self.payload_bytes = 0
        self.dirs: set[str] = set()
        self.entries: set[str] = set()
        self.metadata: dict[str, tuple[str, int, int, int, int, str | None]] = {}
        self._current_file: str | None = None
        self._current_data_left = 0
        self._current_hash: Any = None
        self._buf = bytearray()
        self._pending = 0
        self._zero_run = 0
        self._ended = False
        self._pending_long_name: str | None = None
        self._capturing_long = False
        self._long_left = 0
        self._long_buf = bytearray()

    def feed(self, chunk: bytes) -> None:
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise GuardError("tar stream yielded invalid data")
        raw = bytes(chunk)
        if not raw:
            return
        self.total_bytes += len(raw)
        if self.total_bytes > self.max_bytes:
            raise GuardError("tar stream exceeds byte bound")
        if self._ended and any(raw):
            raise GuardError("tar stream has data after end-of-archive")
        self._buf.extend(raw)
        self._drain()

    def _drain(self) -> None:
        while self._buf:
            if self._pending:
                take = min(len(self._buf), self._pending)
                if self._capturing_long and self._long_left:
                    wanted = min(take, self._long_left)
                    self._long_buf.extend(self._buf[:wanted])
                    self._long_left -= wanted
                elif self._current_file is not None and self._current_data_left:
                    wanted = min(take, self._current_data_left)
                    self._current_hash.update(self._buf[:wanted])
                    self._current_data_left -= wanted
                    if self._current_data_left == 0:
                        entry = self.metadata[self._current_file]
                        self.metadata[self._current_file] = (*entry[:5], self._current_hash.hexdigest())
                        self._current_file = None
                        self._current_hash = None
                del self._buf[:take]
                self._pending -= take
                if self._capturing_long and self._long_left == 0:
                    self._finish_long_name()
                continue
            if len(self._buf) < 512:
                return
            block = bytes(self._buf[:512])
            del self._buf[:512]
            if self._ended:
                if block != ZERO_BLOCK:
                    raise GuardError("tar stream has nonzero data after end-of-archive")
                continue
            if block == ZERO_BLOCK:
                self._zero_run += 1
                if self._zero_run == 2:
                    self._ended = True
                elif self._zero_run > 2:
                    raise GuardError("tar stream has an unexpected extra terminator")
                continue
            if self._zero_run:
                raise GuardError("tar stream has a single zero block before archive end")
            self._parse_header(block)

    def _finish_long_name(self) -> None:
        raw = bytes(self._long_buf)
        self._long_buf.clear()
        self._capturing_long = False
        if not raw or raw[-1] != 0 or b"\0" in raw[:-1] or len(raw) > 4097:
            raise GuardError("tar GNU long name has an invalid terminator or length")
        try:
            text = raw[:-1].decode("utf-8")
        except UnicodeDecodeError:
            raise GuardError("tar GNU long name is not UTF-8") from None
        if not text or self._pending_long_name is not None:
            raise GuardError("tar GNU long name is empty or duplicated")
        self._pending_long_name = text

    def _normalize_path(self, full: str, *, is_dir: bool) -> str:
        if any(ord(ch) < 32 or ch == "\x7f" or ch == "\\" for ch in full):
            raise GuardError("tar member path contains a control character")
        if full.startswith("/"):
            raise GuardError("tar member path is absolute")
        while full.startswith("./"):
            full = full[2:]
        if full.endswith("/"):
            if not is_dir or full.endswith("//"):
                raise GuardError("tar non-directory member has a trailing slash")
            full = full[:-1]
        if full in ("", "."):
            return "."
        parts = full.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise GuardError("tar member path traverses or has an empty component")
        if any(not all(ch.isalnum() or ch in "._@+-" for ch in part) for part in parts):
            raise GuardError("tar member path contains unsupported characters")
        if any(token in part.lower() for part in parts for token in DENY):
            raise GuardError("tar member path contains a denied fixture/project name")
        return full

    def _validate_native_entry(
        self, normalized: str, *, is_dir: bool, mode: int, size: int
    ) -> None:
        node = self.expected_node_name
        if normalized == ".":
            if not is_dir or mode != 0o1777 or self.entries:
                raise GuardError("tar volume root must be the first directory with pinned mode")
            return
        parts = normalized.split("/")
        if parts[0] not in (".erlang.cookie", "mnesia"):
            raise GuardError("tar contains an unexpected top-level broker-volume entry")
        if normalized == ".erlang.cookie":
            if is_dir or len(parts) != 1 or mode != 0o400 or not (1 <= size <= 128):
                raise GuardError("tar Erlang cookie does not match the pinned regular-file policy")
            return
        if normalized == "mnesia":
            if not is_dir or mode != 0o755:
                raise GuardError("tar mnesia directory does not match the pinned fixture")
            return
        if len(parts) < 2:
            raise GuardError("tar contains an unexpected mnesia entry")
        branch = parts[1]
        if branch == node:
            if len(parts) == 2 and (not is_dir or mode != 0o755):
                raise GuardError("tar node directory does not match the expected node and mode")
            if len(parts) > 2 and ((is_dir and mode != 0o755) or (not is_dir and mode != 0o644)):
                raise GuardError("tar node-tree member has an unexpected type/mode")
        elif branch == node + "-feature_flags":
            if len(parts) != 2 or is_dir or mode != 0o644:
                raise GuardError("tar feature-flags entry does not match the pinned fixture")
        elif branch == node + "-plugins-expand":
            if len(parts) != 2 or not is_dir or mode != 0o755:
                raise GuardError("tar plugins-expand entry does not match the pinned fixture")
        else:
            raise GuardError("tar mnesia tree is for an unexpected broker node")

    def _parse_header(self, block: bytes) -> None:
        stored_checksum = _parse_octal(block[148:156], "checksum")
        expected_checksum = sum(block[:148]) + 8 * 32 + sum(block[156:])
        if stored_checksum != expected_checksum:
            raise GuardError("tar member checksum mismatch")
        typeflag = block[156:157]
        if typeflag not in (b"0", b"\0", b"5", b"L"):
            raise GuardError("tar contains a link, unsupported extension or special member")
        magic, version = block[257:263], block[263:265]
        if (magic, version) not in ((b"ustar\0", b"00"), (b"ustar ", b" \0")):
            raise GuardError("tar header is not a supported ustar/GNU header")
        try:
            name = block[0:100].split(b"\0", 1)[0].decode("utf-8")
            prefix = block[345:500].split(b"\0", 1)[0].decode("utf-8")
        except UnicodeDecodeError:
            raise GuardError("tar member path is not UTF-8") from None
        size = _parse_octal(block[124:136], "size")
        mode = _parse_octal(block[100:108], "mode")
        uid = _parse_octal(block[108:116], "uid")
        gid = _parse_octal(block[116:124], "gid")
        _parse_octal(block[136:148], "mtime")
        if _parse_octal(block[329:337], "devmajor", allow_empty_zero=True) != 0 or _parse_octal(block[337:345], "devminor", allow_empty_zero=True) != 0:
            raise GuardError("tar member has unexpected device numbers")
        if typeflag == b"L":
            if (
                self._capturing_long or self._pending_long_name is not None
                or name not in ("././@LongLink", "@LongLink") or prefix
                or uid != 0 or gid != 0 or mode != 0 or not (1 <= size <= 4096)
            ):
                raise GuardError("tar GNU long-name extension is unexpected or malformed")
            self._capturing_long = True
            self._long_left = size
            self._long_buf.clear()
            self._pending = ((size + 511) // 512) * 512
            return
        if self._capturing_long:
            raise GuardError("tar GNU long-name extension is incomplete")
        if self._pending_long_name is not None:
            full = self._pending_long_name
            long_bytes = full.encode("utf-8")
            if prefix or len(long_bytes) < 100 or block[0:100] != long_bytes[:100]:
                raise GuardError("tar GNU long-name placeholder disagrees with following header")
            self._pending_long_name = None
        else:
            full = f"{prefix}/{name}" if prefix else name
        is_dir = typeflag == b"5"
        normalized = self._normalize_path(full, is_dir=is_dir)
        if normalized in self.entries:
            raise GuardError("tar member path is duplicated")
        if uid != self.expected_uid or gid != self.expected_gid:
            raise GuardError("tar member ownership differs from the pinned RabbitMQ broker identity")
        if is_dir and size != 0:
            raise GuardError("tar directory has a nonzero size")
        if normalized != ".":
            parent = normalized.rsplit("/", 1)[0] if "/" in normalized else "."
            if parent not in self.dirs:
                raise GuardError("tar member appears before its validated parent directory")
        self._validate_native_entry(normalized, is_dir=is_dir, mode=mode, size=size)
        if is_dir:
            self.dirs.add(normalized)
        else:
            self.payload_bytes += size
            if self.payload_bytes > self.max_bytes:
                raise GuardError("tar payload exceeds byte bound")
            self._pending = ((size + 511) // 512) * 512
        self.entries.add(normalized)
        if is_dir:
            self.metadata[normalized] = ("dir", uid, gid, mode, 0, None)
        else:
            digest = hashlib.sha256().hexdigest() if size == 0 else None
            self.metadata[normalized] = ("file", uid, gid, mode, size, digest)
            if size > 0:
                self._current_file = normalized
                self._current_data_left = size
                self._current_hash = hashlib.sha256()
        self.members += 1
        if self.members > MAX_RMQ_MEMBERS:
            raise GuardError("tar member count exceeds bound")

    def finish(self) -> None:
        if self._buf or self._pending or self._capturing_long or self._pending_long_name is not None or self._current_file is not None or not self._ended:
            raise GuardError("tar stream is incomplete or missing end-of-archive")
        node = self.expected_node_name
        required = {
            ".", ".erlang.cookie", "mnesia", f"mnesia/{node}",
            f"mnesia/{node}-feature_flags", f"mnesia/{node}-plugins-expand",
        }
        if not required <= self.entries or self.members < len(required):
            raise GuardError("tar stream does not contain the complete pinned broker-volume tree")


def validate_tar_bytes(
    raw: bytes, *, expected_uid: int, expected_gid: int, expected_node_name: str
) -> TarTreeValidator:
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_RMQ_TAR_BYTES:
        raise GuardError("tar archive size is invalid")
    validator = TarTreeValidator(
        expected_uid=expected_uid, expected_gid=expected_gid,
        expected_node_name=expected_node_name,
    )
    for offset in range(0, len(raw), 4096):
        validator.feed(raw[offset : offset + 4096])
    validator.finish()
    return validator


def _write_private_env(path: Path, values: dict[str, str]) -> None:
    lines = []
    for key, value in values.items():
        if not key.isalnum() and not key.replace("_", "").isalnum():
            raise GuardError("invalid fixture environment key")
        if any(ch in value for ch in ("\n", "\r", "\0")):
            raise GuardError("fixture environment value contains a newline")
        lines.append(f"{key}={value}\n")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("".join(lines))
    os.chmod(path, 0o600)


def _inspect_container(name: str) -> dict:
    return json.loads(_ok(["inspect", name]).decode("utf-8"))[0]


def _inspect_labels(kind: str, name: str, *, cleanup: bool = False) -> dict | None:
    if kind not in ("container", "volume", "network"):
        raise GuardError("unsupported fixture object type")
    template = "{{json .Config.Labels}}" if kind == "container" else "{{json .Labels}}"
    cp = _run(["inspect", "--type", kind, "--format", template, name], timeout=15)
    if cp.returncode != 0:
        error = cp.stderr.decode("utf-8", errors="replace").strip().lower()
        missing = (
            (kind == "container" and "no such container:" in error)
            or (kind == "volume" and "no such volume" in error)
            or (kind == "network" and error.startswith("error response from daemon: network ") and error.endswith(" not found"))
        )
        transient = cleanup and (
            "removal of container" in error or "already in progress" in error or "is being removed" in error
        )
        if missing or transient:
            return None
        raise AssertionError(f"fixture {kind} inspection failed with exit {cp.returncode}")
    if cp.stdout.strip() in (b"null", b""):
        return {}
    return json.loads(cp.stdout.decode("utf-8"))


def _local_engine_id() -> str:
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise GuardError("recovery drill requires the local default Docker context, not environment overrides")
    context = _ok(["context", "show"], timeout=15).decode().strip()
    if context != "default":
        raise GuardError("recovery drill requires the local default Docker context")
    info = json.loads(_ok(["info", "--format", "{{json .}}"], timeout=20).decode("utf-8"))
    if info.get("OSType") != "linux" or info.get("Architecture") not in ("x86_64", "amd64"):
        raise GuardError("recovery drill requires a local linux/amd64 Docker engine")
    engine_id = info.get("ID")
    if not isinstance(engine_id, str) or not engine_id:
        raise GuardError("Docker engine identity is unavailable")
    return engine_id


def _verify_network(name: str, run_id: str) -> None:
    labels = _inspect_labels("network", name)
    _require_owned_labels(labels, run_id)
    info = json.loads(_ok(["network", "inspect", name], timeout=15).decode("utf-8"))[0]
    if info.get("Internal") is not True or info.get("Driver") != "bridge" or info.get("Labels") != labels:
        raise GuardError("fixture network is not an isolated owned internal bridge")
    if info.get("Containers"):
        raise GuardError("new fixture network unexpectedly has attached containers")


def _verify_broker_container(
    *, name: str, run_id: str, network: str, volume: str, image_id: str, node_name: str, node_host: str
) -> dict:
    info = _inspect_container(name)
    _require_owned_labels(info.get("Config", {}).get("Labels"), run_id)
    if info.get("Image") != image_id or info.get("Config", {}).get("Hostname") != node_host:
        raise GuardError("fixture broker image or hostname differs from plan")
    if _node_from_env(info.get("Config", {}).get("Env")) != node_name:
        raise GuardError("fixture broker node name differs from plan")
    host_config = info.get("HostConfig") or {}
    if host_config.get("NetworkMode") != network or host_config.get("ReadonlyRootfs") is not True:
        raise GuardError("fixture broker network or read-only rootfs differs from plan")
    if (host_config.get("RestartPolicy") or {}).get("Name", "no") != "no":
        raise GuardError("fixture broker must not have a restart policy")
    if host_config.get("PublishAllPorts") is not False:
        raise GuardError("fixture broker must not publish ports")
    bindings = host_config.get("PortBindings") or {}
    if (any(bindings.values()) if isinstance(bindings, dict) else bool(bindings)):
        raise GuardError("fixture broker has host port bindings")
    ports = (info.get("NetworkSettings") or {}).get("Ports") or {}
    if any(v for v in ports.values()):
        raise GuardError("fixture broker has published ports")
    mounts = info.get("Mounts") or []
    if (
        len(mounts) != 1
        or mounts[0].get("Type") != "volume"
        or mounts[0].get("Name") != volume
        or mounts[0].get("Destination") != "/var/lib/rabbitmq"
        or mounts[0].get("RW") is not True
    ):
        raise GuardError("fixture broker must mount only its owned data volume")
    attached_networks = set((info.get("NetworkSettings") or {}).get("Networks", {}))
    if attached_networks != {network}:
        raise GuardError("fixture broker is attached to an unexpected network")
    if info.get("RestartCount") != 0:
        raise GuardError("fixture broker has unexpected restarts")
    return info


def _rabbitmq_identity(image_id: str) -> tuple[int, int]:
    line = _ok(
        ["run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "getent", image_id, "passwd", "rabbitmq"],
        timeout=20,
    ).decode("utf-8").strip()
    parts = line.split(":")
    if len(parts) < 4:
        raise GuardError("pinned image rabbitmq identity is unavailable")
    uid, gid = int(parts[2]), int(parts[3])
    if uid <= 0 or gid <= 0:
        raise GuardError("pinned image rabbitmq identity is not non-root")
    return uid, gid


def _fixture_message(tag: str, qi: int, seq: int) -> tuple[str, bytes, str]:
    uid = f"evt-{tag}-{qi}-{seq}"
    mid = f"mid-{tag}-{qi}-{seq}"
    body = json.dumps(
        {"event_uid": uid, "seq": seq, "tag": tag, "synthetic": True},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return mid, body, uid


def _amqp_client(
    *,
    network: str,
    host: str,
    mode: str,
    tag: str,
    queue0: str,
    queue1: str,
    user: str,
    password: str,
    expected_count: int,
    deps: Path,
    work: Path,
    run_id: str,
    python_image_id: str,
    timeout: float = 180.0,
) -> dict:
    envfile = work / f"amqp-{mode}-{secrets.token_hex(4)}.env"
    _write_private_env(
        envfile,
        {
            "AMQP_MODE": mode,
            "AMQP_HOST": host,
            "AMQP_USER": user,
            "AMQP_PASSWORD": password,
            "AMQP_TAG": tag,
            "AMQP_Q0": queue0,
            "AMQP_Q1": queue1,
            "AMQP_EXPECTED_COUNT": str(expected_count),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    helper_name = f"fxrec-test-rmq-amqp-{mode}-{secrets.token_hex(4)}"
    cmd = [
        "run", "--rm", "-i", "--pull", "never", "--network", network,
        "--name", helper_name,
        "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}",
        "--read-only", "--user", "65534:65534", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,noexec,nosuid,size=8m",
        "--env-file", str(envfile), "-e", "PYTHONPATH=/deps",
        "-v", f"{deps}:/deps:ro", "--entrypoint", "python3", python_image_id, "-",
    ]
    cp = _run(cmd, input_bytes=_AMQP_SCRIPT.encode("utf-8"), timeout=timeout)
    if cp.returncode != 0:
        detail = cp.stderr.decode("utf-8", errors="replace").replace(password, "[redacted]")
        raise AssertionError(f"AMQP fixture client {mode} failed ({cp.returncode}): {detail[-500:]}")
    try:
        return json.loads(cp.stdout.decode("utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise AssertionError("AMQP fixture client returned malformed evidence") from None


def _start_broker(
    *,
    name: str,
    network: str,
    volume: str,
    node_host: str,
    node_name: str,
    user: str,
    password: str,
    run_id: str,
    image_id: str,
    work: Path,
) -> None:
    envfile = work / f"broker-{secrets.token_hex(4)}.env"
    _write_private_env(
        envfile,
        {
            "RABBITMQ_NODENAME": node_name,
            "RABBITMQ_DEFAULT_USER": user,
            "RABBITMQ_DEFAULT_PASS": password,
        },
    )
    _ok(
        [
            "run", "-d", "--name", name, "--hostname", node_host,
            "--network", network, "--pull", "never", "--read-only",
            "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}",
            "--env-file", str(envfile), "-v", f"{volume}:/var/lib/rabbitmq", image_id,
        ],
        timeout=60,
    )
    _verify_broker_container(
        name=name, run_id=run_id, network=network, volume=volume,
        image_id=image_id, node_name=node_name, node_host=node_host,
    )


def _capture_chunks(
    *, volume: str, image_id: str, uid: int, gid: int, validator: TarTreeValidator,
    run_id: str, timeout: float = 120.0,
) -> Iterator[bytes]:
    helper_name = f"fxrec-test-rmq-tar-capture-{secrets.token_hex(4)}"
    cmd = [
        _docker_bin(), "run", "--rm", "--pull", "never", "--network", "none",
        "--name", helper_name, "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}",
        "--read-only", "--user", f"{uid}:{gid}", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "-v", f"{volume}:/src:ro",
        "--entrypoint", "tar", image_id, "-C", "/src", "-cf", "-", ".",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    timer = threading.Timer(timeout, proc.kill)
    timer.start()
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            validator.feed(chunk)
            yield chunk
        returncode = proc.wait(timeout=timeout)
        if returncode != 0:
            raise AssertionError(f"synthetic volume tar capture failed with exit {returncode}")
        validator.finish()
    finally:
        timer.cancel()
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _restore_tar_stream(
    *, volume: str, image_id: str, uid: int, gid: int, chunks: Iterator[bytes],
    run_id: str, timeout: float = 120.0,
) -> None:
    # Isolated non-root tar extraction into the probe-verified empty data directory; the
    # existing pinned image directory metadata provides ownership/mode, with no chown/chmod or
    # broker entrypoint from this helper.
    helper_name = f"fxrec-test-rmq-tar-restore-{secrets.token_hex(4)}"
    cmd = [
        _docker_bin(), "run", "--rm", "-i", "--pull", "never", "--network", "none",
        "--name", helper_name, "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}",
        "--read-only", "--user", f"{uid}:{gid}", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "-v", f"{volume}:/var/lib/rabbitmq",
        "--entrypoint", "tar", image_id, "-C", "/var/lib/rabbitmq", "-k", "-xf", "-",
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    timer = threading.Timer(timeout, proc.kill)
    timer.start()
    try:
        assert proc.stdin is not None
        try:
            for chunk in chunks:
                proc.stdin.write(chunk)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            raise AssertionError("synthetic volume tar restore rejected input") from None
        returncode = proc.wait(timeout=timeout)
        if returncode != 0:
            raise AssertionError(f"synthetic volume tar restore failed with exit {returncode}")
    finally:
        timer.cancel()
        if proc.stdin is not None and not proc.stdin.closed:
            proc.stdin.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _probe_empty_target_volume(
    *, volume: str, image_id: str, uid: int, gid: int, run_id: str
) -> tuple[bool, str]:
    helper_name = f"fxrec-test-rmq-volprobe-{secrets.token_hex(4)}"
    cp = _run(
        [
            "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
            "--name", helper_name, "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}",
            "--user", f"{uid}:{gid}", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "-v", f"{volume}:/var/lib/rabbitmq", "--entrypoint", "sh", image_id,
            "-ec", 'test -z "$(ls -A /var/lib/rabbitmq)" && test -w /var/lib/rabbitmq && stat -c "%u:%g:%a" /var/lib/rabbitmq',
        ],
        timeout=30,
    )
    if cp.returncode != 0:
        return False, ""
    return True, cp.stdout.decode("utf-8").strip()


def _assert_absent(kind: str, name: str) -> None:
    if _inspect_labels(kind, name) is not None:
        raise GuardError(f"synthetic fixture {kind} name already exists: {name}")


def _owned_remove_container(name: str, run_id: str) -> None:
    labels = _inspect_labels("container", name)
    if labels is None:
        return
    _require_owned_labels(labels, run_id)
    _ok(["rm", "-f", name], timeout=30)


def _owned_remove_volume(name: str, run_id: str) -> None:
    labels = _inspect_labels("volume", name)
    if labels is None:
        return
    _require_owned_labels(labels, run_id)
    attached = _ok(["ps", "-aq", "--no-trunc", "--filter", f"volume={name}"], timeout=20).decode().split()
    if attached:
        raise GuardError("refusing to remove a fixture volume with remaining container attachments")
    _ok(["volume", "rm", name], timeout=30)


def _owned_remove_network(name: str, run_id: str) -> None:
    labels = _inspect_labels("network", name)
    if labels is None:
        return
    _require_owned_labels(labels, run_id)
    count = int(_ok(["network", "inspect", "--format", "{{len .Containers}}", name], timeout=20).decode().strip())
    if count != 0:
        raise GuardError("refusing to remove a fixture network with remaining endpoint attachments")
    _ok(["network", "rm", name], timeout=30)


def _owned_container_ids(run_id: str) -> list[str]:
    _validate_run_id(run_id)
    output = _ok(
        [
            "ps", "-aq", "--no-trunc",
            "--filter", f"label={TEST_LABEL}=true",
            "--filter", f"label={RUN_LABEL}={run_id}",
        ],
        timeout=20,
    ).decode().split()
    return output


def _cleanup_run(run_id: str, created_volumes: list[str], created_networks: list[str]) -> None:
    errors: list[str] = []
    filters = ["--filter", f"label={TEST_LABEL}=true", "--filter", f"label={RUN_LABEL}={run_id}"]
    for _attempt in range(20):
        errors.clear()
        containers = _owned_container_ids(run_id)
        if containers:
            errors.append("scoped fixture containers remain")
        for container_id in containers:
            try:
                labels = _inspect_labels("container", container_id, cleanup=True)
                if labels is None:
                    continue
                _require_owned_labels(labels, run_id)
                cp = _run(["rm", "-f", container_id], timeout=30)
                if cp.returncode != 0:
                    error = cp.stderr.decode("utf-8", errors="replace").lower()
                    if "no such" not in error and "already in progress" not in error and "is being removed" not in error:
                        errors.append("container removal failed")
            except Exception as exc:
                errors.append(f"container cleanup failed: {type(exc).__name__}")
        for volume in reversed(created_volumes):
            try:
                if _inspect_labels("volume", volume) is not None:
                    _owned_remove_volume(volume, run_id)
            except Exception as exc:
                errors.append(f"volume cleanup failed: {type(exc).__name__}")
        for network in reversed(created_networks):
            try:
                if _inspect_labels("network", network) is not None:
                    _owned_remove_network(network, run_id)
            except Exception as exc:
                errors.append(f"network cleanup failed: {type(exc).__name__}")
        remaining_containers = _owned_container_ids(run_id)
        remaining_volumes = _ok(["volume", "ls", "-q", *filters], timeout=20).decode().split()
        remaining_networks = _ok(["network", "ls", "-q", *filters], timeout=20).decode().split()
        if not remaining_containers and not remaining_volumes and not remaining_networks:
            if not errors:
                return
        else:
            errors.append("scoped fixture remnants remain")
        time.sleep(0.2)
    raise GuardError("; ".join(dict.fromkeys(errors)) or "scoped fixture cleanup failed")


class RabbitMqColdBackupDrillTest(unittest.TestCase):
    def test_guard_rejects_running_shared_mismatched_and_nonempty_targets(self) -> None:
        run_id = "fxrecrmqabcdef12"
        labels = {TEST_LABEL: "true", RUN_LABEL: run_id}
        image_id = "sha256:" + "a" * 64
        source_info = {
            "State": {"Running": False},
            "Image": image_id,
            "Config": {"Labels": dict(labels), "Env": ["RABBITMQ_NODENAME=rabbit@fxrec-rmq-node"]},
            "Mounts": [
                {"Type": "volume", "Name": "fxrec-test-vol-src", "Destination": "/var/lib/rabbitmq", "RW": True}
            ],
        }
        kwargs = dict(
            source_name="fxrec-test-rmq-src",
            source_info=source_info,
            source_volume="fxrec-test-vol-src",
            source_volume_labels=dict(labels),
            target_volume="fxrec-test-vol-tgt",
            target_volume_labels=dict(labels),
            target_labels=dict(labels),
            image_id=image_id,
            node_name="rabbit@fxrec-rmq-node",
            run_id=run_id,
            target_empty=True,
            target_running=False,
            target_node_name="rabbit@fxrec-rmq-node",
            target_image_id=image_id,
            target_attachments=[],
        )
        validate_rmq_restore_target_guard(**kwargs)
        cases = [
            {**kwargs, "source_info": {**source_info, "State": {"Running": True}}},
            {**kwargs, "target_volume": kwargs["source_volume"]},
            {**kwargs, "image_id": "sha256:" + "b" * 64},
            {**kwargs, "target_image_id": "sha256:" + "b" * 64},
            {**kwargs, "target_node_name": "rabbit@other"},
            {**kwargs, "target_empty": False},
            {**kwargs, "target_running": True},
            {**kwargs, "target_attachments": ["fxrec-test-other"]},
            {**kwargs, "target_volume_labels": {"nope": "x"}},
            {**kwargs, "source_volume_labels": {"nope": "x"}},
            {**kwargs, "run_id": "fxrecrmqother"},
            {**kwargs, "source_name": "dangtai-iiot-platform"},
            {**kwargs, "source_info": {**source_info, "Mounts": [{**source_info["Mounts"][0], "Type": "bind"}]}},
            {**kwargs, "source_info": {**source_info, "Mounts": [{**source_info["Mounts"][0], "Name": "other"}]}},
            {**kwargs, "source_info": {**source_info, "Mounts": source_info["Mounts"] * 2}},
        ]
        for case in cases:
            with self.assertRaises(GuardError):
                validate_rmq_restore_target_guard(**case)

        def build_tar(entries, fmt=tarfile.USTAR_FORMAT):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w:", format=fmt) as tf:
                for name, data, mode, uid, gid, typeflag in entries:
                    info = tarfile.TarInfo(name)
                    info.mode, info.uid, info.gid = mode, uid, gid
                    info.type = typeflag
                    if data is None:
                        info.size = 0
                        tf.addfile(info)
                    else:
                        info.size = len(data)
                        tf.addfile(info, io.BytesIO(data))
            return stream.getvalue()

        node = "rabbit@fxrec-rmq-node"
        base = [
            (".", None, 0o1777, 100, 101, tarfile.DIRTYPE),
            (".erlang.cookie", b"x", 0o400, 100, 101, tarfile.REGTYPE),
            ("mnesia", None, 0o755, 100, 101, tarfile.DIRTYPE),
            (f"mnesia/{node}", None, 0o755, 100, 101, tarfile.DIRTYPE),
            (f"mnesia/{node}-feature_flags", b"flags", 0o644, 100, 101, tarfile.REGTYPE),
            (f"mnesia/{node}-plugins-expand", None, 0o755, 100, 101, tarfile.DIRTYPE),
        ]
        valid = build_tar(base)
        parsed = validate_tar_bytes(valid, expected_uid=100, expected_gid=101, expected_node_name=node)
        self.assertEqual(parsed.members, len(base))
        self.assertEqual(parsed.metadata[".erlang.cookie"][5], hashlib.sha256(b"x").hexdigest())
        long_file = f"mnesia/{node}/" + "a" * 80
        long_tar = build_tar(
            [*base, (long_file, b"z", 0o644, 100, 101, tarfile.REGTYPE)],
            tarfile.GNU_FORMAT,
        )
        self.assertIn(b"././@LongLink", long_tar)
        parsed_long = validate_tar_bytes(long_tar, expected_uid=100, expected_gid=101, expected_node_name=node)
        self.assertEqual(parsed_long.metadata[long_file][5], hashlib.sha256(b"z").hexdigest())
        b_long_header = long_tar.find(b"././@LongLink")
        self.assertGreaterEqual(b_long_header, 0)
        b_long_size = int(long_tar[b_long_header + 124 : b_long_header + 136].strip(b"\0 ") or b"0", 8)
        b_next_header = b_long_header + 512 + ((b_long_size + 511) // 512) * 512
        bad_placeholder = bytearray(long_tar)
        bad_placeholder[b_next_header] = ord("X") if bad_placeholder[b_next_header] != ord("X") else ord("Y")
        bad_placeholder[b_next_header + 148 : b_next_header + 156] = b"        "
        fixed_checksum = sum(bad_placeholder[b_next_header : b_next_header + 512])
        bad_placeholder[b_next_header + 148 : b_next_header + 156] = f"{fixed_checksum:06o}\0 ".encode("ascii")
        long_duplicate_tar = build_tar(
            [*base, (long_file, b"z", 0o644, 100, 101, tarfile.REGTYPE), (long_file, b"z", 0o644, 100, 101, tarfile.REGTYPE)],
            tarfile.GNU_FORMAT,
        )
        bad_cases = [
            build_tar([("../escape", b"x", 0o600, 100, 101, tarfile.REGTYPE)]),
            build_tar([*base, ("/evil", b"x", 0o644, 100, 101, tarfile.REGTYPE)]),
            build_tar([("/", None, 0o1777, 100, 101, tarfile.DIRTYPE)]),
            build_tar([(".", None, 0o755, 0, 0, tarfile.DIRTYPE)]),
            build_tar([(".", None, 0o1777, 100, 101, tarfile.DIRTYPE), ("evil", b"x", 0o644, 100, 101, tarfile.REGTYPE)]),
            build_tar([e for e in base if e[0] != ".erlang.cookie"]),
            build_tar([(e[0], b"", 0o400, 100, 101, e[5]) if e[0] == ".erlang.cookie" else e for e in base]),
            build_tar([(e[0], e[1], 0o600 if e[0] == ".erlang.cookie" else e[2], e[3], e[4], e[5]) for e in base]),
            build_tar([(e[0], e[1], e[2], 0 if e[0] == ".erlang.cookie" else e[3], e[4], e[5]) for e in base]),
            build_tar([*base, (f"mnesia/{node}/bad", b"z", 0o755, 100, 101, tarfile.REGTYPE)]),
            build_tar([(e[0].replace(node, "rabbit@other-node"), e[1], e[2], e[3], e[4], e[5]) for e in base]),
            build_tar([*base, (f"mnesia/{node}/link", None, 0o777, 100, 101, tarfile.SYMTYPE)]),
            build_tar([*base, base[1]]),
            long_tar[:-1024] + b"x" * 1024,
            valid[:100] + b"1" + valid[101:],
            valid[:1024],
            long_tar[:1024],
            bytes(bad_placeholder),
            long_duplicate_tar,
        ]
        for index, raw in enumerate(bad_cases):
            with self.subTest(bad_tar=index), self.assertRaises(GuardError):
                validate_tar_bytes(raw, expected_uid=100, expected_gid=101, expected_node_name=node)

    @unittest.skipUnless(
        os.environ.get("FACTORIX_RMQ_RECOVERY_DRILL") == "1",
        "set FACTORIX_RMQ_RECOVERY_DRILL=1 to run the disposable RabbitMQ cold recovery drill",
    )
    def test_cold_same_node_encrypted_archive_restore_preserves_persistent_backlog(self) -> None:
        if shutil.which(_docker_bin()) is None:
            self.fail("docker CLI unavailable for opted-in RabbitMQ recovery drill")
        lock = json.loads((ROOT / "infrastructure" / "distribution" / "image-lock.json").read_text(encoding="utf-8"))
        locked = lock["images"]["rabbitmq"]
        source_image = locked["source"]
        image_id = locked["image_id"]
        cp = _run(["image", "inspect", "--format", "{{.Id}}", source_image], timeout=20)
        if cp.returncode == 0:
            self.assertEqual(cp.stdout.decode().strip(), image_id)
        else:
            # Managed installations cache the exact platform manifest under
            # the distribution alias instead of tagging a multi-arch index.
            image_id = locked["manifest_digest"]
            self.assertRegex(image_id, r"^sha256:[0-9a-f]{64}$")
            observed = _ok(
                ["image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", locked["alias"]],
                timeout=20,
            ).decode("ascii").split()
            self.assertEqual(observed, [image_id, "linux/amd64"])
        python_image_id = _ok(["image", "inspect", "--format", "{{.Id}}", PYTHON_CLIENT_IMAGE], timeout=20).decode().strip()
        self.assertRegex(python_image_id, r"^sha256:[0-9a-f]{64}$")
        deps = recovery_deps()
        if not (deps / "aio_pika").is_dir():
            self.fail("cached Python 3.12 AMQP client dependency is unavailable")
        uid, gid = _rabbitmq_identity(image_id)
        engine_id = _local_engine_id()

        tag = secrets.token_hex(4)
        run_id = "fxrecrmq" + secrets.token_hex(4)
        node_host = f"fxrec-rmq-{tag}"
        node_name = f"rabbit@{node_host}"
        source = f"fxrec-test-rmq-src-{tag}"
        target = f"fxrec-test-rmq-tgt-{tag}"
        source_volume = f"fxrec-test-vol-rmq-src-{tag}"
        target_volume = f"fxrec-test-vol-rmq-tgt-{tag}"
        source_net = f"fxrec-test-net-rmq-src-{tag}"
        target_net = f"fxrec-test-net-rmq-tgt-{tag}"
        user = "fxrec_" + secrets.token_hex(4)
        password = secrets.token_urlsafe(24)
        queue0, queue1 = "q-quorum-" + tag, "q-classic-" + tag
        expected_count = 3
        expected_by_queue = {name: [] for name in (queue0, queue1)}
        for qi, queue in enumerate((queue0, queue1)):
            for seq in range(expected_count):
                mid, body, event_uid = _fixture_message(tag, qi, seq)
                expected_by_queue[queue].append(
                    {
                        "message_id": mid,
                        "body_sha256": hashlib.sha256(body).hexdigest(),
                        "body_bytes": len(body),
                        "event_uid": event_uid,
                        "content_type": "application/json",
                        "delivery_mode": 2,
                    }
                )
        created_volumes: list[str] = []
        created_networks: list[str] = []
        primary_error: BaseException | None = None
        try:
            with tempfile.TemporaryDirectory(prefix="fxrec-rmq-drill-") as work_s:
                work = Path(work_s)
                os.chmod(work, 0o700)
                key_path = work / "key.hex"
                generate_key_file(key_path)
                key_source = load_key_source(key_file=key_path)
                archive_path = work / "rmq-cold-drill.fxr"

                for kind, names in (
                    ("container", [source, target]),
                    ("volume", [source_volume, target_volume]),
                    ("network", [source_net, target_net]),
                ):
                    for name in names:
                        _assert_absent(kind, name)
                for network in (source_net, target_net):
                    _ok(
                        ["network", "create", "--internal", "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}", network],
                        timeout=30,
                    )
                    created_networks.append(network)
                    _verify_network(network, run_id)
                for volume in (source_volume, target_volume):
                    _ok(
                        ["volume", "create", "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}", volume],
                        timeout=30,
                    )
                    created_volumes.append(volume)
                    _require_owned_labels(_inspect_labels("volume", volume), run_id)

                _start_broker(
                    name=source, network=source_net, volume=source_volume,
                    node_host=node_host, node_name=node_name, user=user, password=password,
                    run_id=run_id, image_id=image_id, work=work,
                )
                labels = {TEST_LABEL: "true", RUN_LABEL: run_id}
                populated = _amqp_client(
                    network=source_net, host=source, mode="populate", tag=tag,
                    queue0=queue0, queue1=queue1, user=user, password=password,
                    expected_count=expected_count, deps=deps, work=work, run_id=run_id,
                    python_image_id=python_image_id,
                )
                self.assertEqual(populated["confirmed"], expected_count * 2)
                self.assertEqual(set(populated["counts"].values()), {expected_count})
                self.assertEqual(_local_engine_id(), engine_id)

                running_source = _inspect_container(source)
                self.assertTrue(running_source["State"]["Running"])
                with self.assertRaises(GuardError):
                    validate_rmq_restore_target_guard(
                        source_name=source, source_info=running_source,
                        source_volume=source_volume, source_volume_labels=_inspect_labels("volume", source_volume) or {},
                        target_volume=target_volume, target_volume_labels=_inspect_labels("volume", target_volume) or {},
                        target_labels=labels, image_id=image_id, node_name=node_name, run_id=run_id,
                        target_empty=True, target_running=False,
                    )

                _ok(["stop", "--time", "30", source], timeout=60)
                stopped = _inspect_container(source)
                self.assertFalse(stopped["State"]["Running"])
                self.assertEqual(stopped["State"].get("ExitCode"), 0)
                self.assertEqual(stopped.get("RestartCount"), 0)
                source_attached = _ok(["ps", "-aq", "--no-trunc", "--filter", f"volume={source_volume}"], timeout=20).decode().split()
                self.assertEqual(set(source_attached), {stopped["Id"]})

                capture_started = utc_now_iso()
                validator = TarTreeValidator(expected_uid=uid, expected_gid=gid, expected_node_name=node_name)
                with ArchiveWriter(archive_path, key_source=key_source, chunk_size=65536) as writer:
                    entry = writer.add_file_stream(
                        RMQ_TAR_PATH,
                        _capture_chunks(
                            volume=source_volume, image_id=image_id, uid=uid, gid=gid,
                            validator=validator, run_id=run_id,
                        ),
                        component="rmq",
                    )
                    capture_completed = utc_now_iso()
                    self.assertGreater(validator.members, 1)
                    raw_digest = entry["sha256"]
                    raw_bytes = entry["size"]
                    self.assertGreater(raw_bytes, 1024)
                    self.assertLessEqual(raw_bytes, MAX_RMQ_TAR_BYTES)
                    manifest = writer.finish(
                        components={
                            "rmq": {
                                "status": "BACKED_UP",
                                "reason": None,
                                "files": [RMQ_TAR_PATH],
                                "cutoff": {"started_at": capture_started, "completed_at": capture_completed},
                                "verification": {
                                    "tar_sha256": raw_digest,
                                    "tar_bytes": raw_bytes,
                                    "members": validator.members,
                                    "payload_bytes": validator.payload_bytes,
                                    "uid": uid,
                                    "gid": gid,
                                },
                                "details": {
                                    "format": "cold same-node-name RabbitMQ volume tar",
                                    "node_name": node_name,
                                    "image_id": image_id,
                                    "source_stopped": True,
                                    "drill_component_only": True,
                                },
                            }
                        },
                        source={
                            "targets": {
                                "rmq": {
                                    "identity_sha256": hashlib.sha256(node_name.encode()).hexdigest(),
                                    "redacted": True,
                                }
                            }
                        },
                        cutoff={"started_at": capture_started, "completed_at": capture_completed},
                        allow_partial=True,
                    )
                self.assertEqual(manifest["completeness"], "partial")
                self.assertEqual(manifest["scope"]["mode"], "drill_subset")
                self.assertEqual(manifest["scope"]["included_components"], ["rmq"])
                self.assertEqual(entry["sha256"], raw_digest)

                verified = verify_archive(archive_path, key_source)
                try:
                    self.assertEqual(verified.manifest["components"]["rmq"]["status"], "BACKED_UP")
                    with self.assertRaises(ManifestError):
                        require_complete_archive(verified.manifest)
                    self.assertEqual(verified.manifest["components"]["tdengine"]["status"], "NOT_APPLICABLE")
                    self.assertEqual(verified.manifest["components"]["postgres"]["status"], "NOT_APPLICABLE")
                    restored_validator = TarTreeValidator(expected_uid=uid, expected_gid=gid, expected_node_name=node_name)
                    for chunk in verified.iter_file(RMQ_TAR_PATH):
                        restored_validator.feed(chunk)
                    restored_validator.finish()
                    self.assertEqual(restored_validator.members, validator.members)
                    self.assertEqual(restored_validator.payload_bytes, validator.payload_bytes)
                    self.assertEqual(restored_validator.metadata, validator.metadata)

                    target_empty, target_metadata = _probe_empty_target_volume(
                        volume=target_volume, image_id=image_id, uid=uid, gid=gid, run_id=run_id
                    )
                    self.assertEqual(_local_engine_id(), engine_id)
                    target_attachments = _ok(
                        ["ps", "-aq", "--no-trunc", "--filter", f"volume={target_volume}"], timeout=20
                    ).decode().split()
                    self.assertEqual(target_attachments, [])
                    self.assertTrue(target_empty, "target volume is not empty and writable by the pinned non-root broker identity")
                    self.assertEqual(target_metadata, f"{uid}:{gid}:1777")
                    validate_rmq_restore_target_guard(
                        source_name=source, source_info=_inspect_container(source),
                        source_volume=source_volume,
                        source_volume_labels=_inspect_labels("volume", source_volume) or {},
                        target_volume=target_volume,
                        target_volume_labels=_inspect_labels("volume", target_volume) or {},
                        target_labels=labels, image_id=image_id, node_name=node_name, run_id=run_id,
                        target_empty=target_empty, target_running=False,
                        target_node_name=node_name, target_image_id=image_id,
                        target_attachments=target_attachments,
                    )
                    _restore_tar_stream(
                        volume=target_volume,
                        image_id=image_id,
                        uid=uid,
                        gid=gid,
                        chunks=verified.iter_file(RMQ_TAR_PATH),
                        run_id=run_id,
                    )
                    target_validator = TarTreeValidator(expected_uid=uid, expected_gid=gid, expected_node_name=node_name)
                    for chunk in _capture_chunks(
                        volume=target_volume, image_id=image_id, uid=uid, gid=gid,
                        validator=target_validator, run_id=run_id,
                    ):
                        pass
                    self.assertEqual(target_validator.metadata, validator.metadata)
                finally:
                    verified.close()

                _start_broker(
                    name=target, network=target_net, volume=target_volume,
                    node_host=node_host, node_name=node_name, user=user, password=password,
                    run_id=run_id, image_id=image_id, work=work,
                )
                self.assertEqual(_local_engine_id(), engine_id)
                restored = _amqp_client(
                    network=target_net, host=target, mode="verify", tag=tag,
                    queue0=queue0, queue1=queue1, user=user, password=password,
                    expected_count=expected_count, deps=deps, work=work, run_id=run_id,
                    python_image_id=python_image_id,
                )
                for queue in (queue0, queue1):
                    self.assertEqual(restored.get(queue), expected_by_queue[queue], f"restored backlog differs for {queue}")

                after = _inspect_container(source)
                self.assertFalse(after["State"]["Running"])
                self.assertEqual(after["Id"], stopped["Id"])
                self.assertEqual(after.get("RestartCount"), 0)
                self.assertEqual(
                    _ok(["ps", "-aq", "--no-trunc", "--filter", f"volume={source_volume}"], timeout=20).decode().split(),
                    [stopped["Id"]],
                )
                final_validator = TarTreeValidator(expected_uid=uid, expected_gid=gid, expected_node_name=node_name)
                final_digest = hashlib.sha256()
                for chunk in _capture_chunks(
                    volume=source_volume, image_id=image_id, uid=uid, gid=gid,
                    validator=final_validator, run_id=run_id,
                ):
                    final_digest.update(chunk)
                self.assertEqual(final_digest.hexdigest(), raw_digest)
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            try:
                _cleanup_run(run_id, created_volumes, created_networks)
            except Exception as cleanup_exc:
                if primary_error is None:
                    raise
                sys.stderr.write(f"RabbitMQ fixture cleanup warning: {type(cleanup_exc).__name__}\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
