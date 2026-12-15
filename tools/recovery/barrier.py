"""Maintenance barrier participant protocol with leases, heartbeats and epoch fencing.

This is deliberately non-destructive: it only coordinates participants to stop new writes (and
optionally reads) while a backup/restore cutoff is taken. It never resets telemetry, never writes
application data and needs no daemon. Coordinators acquire a lease in an owner-only state directory;
participants observe the lease before starting new operations and explicitly acknowledge when they
are paused. Each acquisition increments a monotonic fencing epoch; stale leases are rejected.

A coordinated snapshot barrier requires the **complete** participant set: every required participant
must register, stop new operations, acknowledge PAUSED for the current lease epoch/token, and renew
its participant lease (heartbeat) so the acknowledgement does not expire. The coordinator must also
renew its own lease. ``assert_snapshot_ready`` is called immediately before taking the snapshot and
rejects a missing, stale, expired or fenced lease as well as missing/expired participant
acknowledgements.

An optional distributed advisory mutex (for example the PostgreSQL session advisory lock backed by
:class:`tools.recovery.docker_ops.PgAdvisoryMutex`) guards acquire/takeover across hosts, mirroring
the existing ``pg_try_advisory_lock`` pattern used by the application. File state is protected by a
POSIX ``flock`` mutex so operations are atomic on a single host.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .errors import (
    BarrierError,
    BarrierHeld,
    BarrierLockUnavailable,
    BarrierTimeout,
    FencedOut,
    FileSafetyError,
    MaintenanceActive,
)
from .fsutil import (
    atomic_replace_private,
    create_exclusive_private,
    ensure_private_dir,
    read_secure_bytes,
    reject_symlink,
    unlink_private,
    write_new_private,
)

BARRIER_PROTOCOL = "factorix.recovery.barrier/1"
# Deterministic signed 64-bit PostgreSQL advisory lock key, matching the repo's derived-key style.
RECOVERY_BARRIER_ADVISORY_KEY = int.from_bytes(
    hashlib.sha256(b"factorix:recovery:maintenance_barrier:v1").digest()[:8], byteorder="big", signed=True
)
_ACTOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_HOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_PAUSE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_MAX_TTL = 3600
_MAX_LEASE_FILE = 16 * 1024


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime:
    if not isinstance(value, str) or not value or len(value) > 64:
        raise BarrierError("barrier timestamp is malformed")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        raise BarrierError("barrier timestamp is malformed") from None
    if parsed.tzinfo is None:
        raise BarrierError("barrier timestamp is missing timezone")
    return parsed.astimezone(timezone.utc)


def _validate_actor(actor_id: str) -> str:
    if not isinstance(actor_id, str) or not _ACTOR_RE.match(actor_id):
        raise BarrierError("participant actor_id is invalid")
    return actor_id


def _validate_holder(holder: str) -> str:
    if not isinstance(holder, str) or not _HOLDER_RE.match(holder):
        raise BarrierError("barrier holder is invalid")
    return holder


def _validate_reason(reason: str) -> str:
    if not isinstance(reason, str) or len(reason) > 512 or _CONTROL_RE.search(reason):
        raise BarrierError("barrier reason is invalid")
    return reason


def _validate_ttl(ttl_seconds: int) -> int:
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or not (1 <= ttl_seconds <= _MAX_TTL):
        raise BarrierError("barrier ttl_seconds must be an integer between 1 and 3600")
    return ttl_seconds


def _strict_json(raw: bytes, label: str) -> Any:
    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise BarrierError(f"{label} contains duplicate JSON keys")
            out[key] = value
        return out

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dups)
    except BarrierError:
        raise
    except Exception:
        raise BarrierError(f"{label} is not valid JSON") from None


@dataclass(frozen=True)
class Lease:
    protocol: str
    barrier_id: str
    token: str = field(repr=False)
    epoch: int
    holder: str
    reason: str
    acquired_at: str
    expires_at: str
    ttl_seconds: int
    block_reads: bool = True
    required_participants: tuple[str, ...] = ()

    def token_sha256(self) -> str:
        return hashlib.sha256(self.token.encode("ascii")).hexdigest()

    def as_dict(self, *, include_token: bool = False) -> dict[str, Any]:
        out = {
            "protocol": self.protocol,
            "barrier_id": self.barrier_id,
            "epoch": self.epoch,
            "holder": self.holder,
            "reason": self.reason,
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
            "ttl_seconds": self.ttl_seconds,
            "block_reads": self.block_reads,
            "required_participants": list(self.required_participants),
            "token_sha256": self.token_sha256(),
        }
        if include_token:
            out["token"] = self.token
        return out


def _lease_from_dict(data: dict[str, Any]) -> Lease:
    try:
        required = data["required_participants"]
        if not isinstance(required, list) or any(not isinstance(a, str) for a in required):
            raise BarrierError("lease required_participants is malformed")
        for actor in required:
            _validate_actor(actor)
        lease = Lease(
            protocol=str(data["protocol"]),
            barrier_id=str(data["barrier_id"]),
            token=str(data["token"]),
            epoch=int(data["epoch"]),
            holder=str(data["holder"]),
            reason=str(data["reason"]),
            acquired_at=str(data["acquired_at"]),
            expires_at=str(data["expires_at"]),
            ttl_seconds=int(data["ttl_seconds"]),
            block_reads=bool(data.get("block_reads", True)),
            required_participants=tuple(required),
        )
    except BarrierError:
        raise
    except Exception:
        raise BarrierError("barrier lease state is malformed") from None
    if lease.protocol != BARRIER_PROTOCOL:
        raise BarrierError("unsupported barrier protocol in state file")
    if not lease.token or _CONTROL_RE.search(lease.token):
        raise BarrierError("barrier lease token is malformed")
    _parse_iso(lease.acquired_at)
    _parse_iso(lease.expires_at)
    return lease


class FcntlFileMutex:
    """Single-host atomic mutex using POSIX flock on an owner-only file."""

    def __init__(self, lock_path: str | os.PathLike[str]) -> None:
        self.path = Path(lock_path)
        self._fd: int | None = None

    def __enter__(self) -> "FcntlFileMutex":
        parent = ensure_private_dir(self.path.parent, create=False, label="barrier mutex directory")
        if reject_symlink(self.path, label="barrier mutex file") is None:
            try:
                write_new_private(self.path, b"", mode=0o600, label="barrier mutex file")
            except FileSafetyError:
                if reject_symlink(self.path, label="barrier mutex file") is None:
                    raise
        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self.path, flags)
        except OSError as exc:
            raise BarrierError(f"barrier mutex file cannot be opened: {exc.strerror or type(exc).__name__}") from exc
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077:
            os.close(fd)
            raise FileSafetyError("barrier mutex file must be an owner-only regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:
            os.close(fd)
            raise BarrierError(f"barrier file lock failed: {exc.strerror or type(exc).__name__}") from exc
        self._fd = fd
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


class MaintenanceBarrier:
    """Lease/fencing coordinator + participant state in an owner-only directory."""

    def __init__(
        self,
        state_dir: str | os.PathLike[str],
        *,
        advisory_mutex: Callable[[], contextlib.AbstractContextManager[Any]] | Any | None = None,
    ) -> None:
        self.state_dir = ensure_private_dir(state_dir, create=True, label="barrier state directory")
        self.participants_dir = ensure_private_dir(self.state_dir / "participants", create=True, label="barrier participants directory")
        self.lease_path = self.state_dir / "lease.json"
        self.epoch_path = self.state_dir / "epoch"
        self.mutex_path = self.state_dir / ".barrier.mutex"
        self.advisory_mutex = advisory_mutex
        self._local_mutex = FcntlFileMutex(self.mutex_path)

    def _participant_path(self, actor_id: str) -> Path:
        digest = hashlib.sha256(actor_id.encode("utf-8")).hexdigest()[:32]
        return self.participants_dir / f"{digest}.json"

    def _read_epoch_unlocked(self) -> int:
        st = reject_symlink(self.epoch_path, label="barrier epoch file")
        if st is None:
            return 0
        raw = read_secure_bytes(self.epoch_path, max_bytes=64, require_private=True, label="barrier epoch file")
        try:
            text = raw.decode("ascii").strip()
            if not text.isdigit() or len(text) > 19:
                raise ValueError
            value = int(text)
        except Exception:
            raise BarrierError("barrier epoch file is malformed") from None
        if value < 0:
            raise BarrierError("barrier epoch file is malformed")
        return value

    def _read_epoch(self) -> int:
        with self._local_mutex:
            return self._read_epoch_unlocked()

    def _write_epoch_unlocked(self, value: int) -> None:
        if value < 0 or value >= 2**63:
            raise BarrierError("barrier epoch overflow")
        atomic_replace_private(self.epoch_path, f"{value}\n".encode("ascii"), mode=0o600, label="barrier epoch file")

    def _read_lease_unlocked(self) -> Lease | None:
        st = reject_symlink(self.lease_path, label="barrier lease file")
        if st is None:
            return None
        raw = read_secure_bytes(self.lease_path, max_bytes=_MAX_LEASE_FILE, require_private=True, label="barrier lease file")
        data = _strict_json(raw, "barrier lease file")
        if not isinstance(data, dict):
            raise BarrierError("barrier lease file must contain an object")
        return _lease_from_dict(data)

    def _write_lease_unlocked(self, lease: Lease) -> None:
        payload = json.dumps(lease.as_dict(include_token=True), sort_keys=True, separators=(",", ":")).encode("utf-8")
        atomic_replace_private(self.lease_path, payload, mode=0o600, label="barrier lease file")

    def _delete_lease_unlocked(self) -> None:
        unlink_private(self.lease_path, label="barrier lease file")

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        with self._local_mutex:
            yield

    @contextlib.contextmanager
    def _acquire_locked(self) -> Iterator[None]:
        with self._local_mutex:
            if self.advisory_mutex is not None:
                mutex = self.advisory_mutex() if callable(self.advisory_mutex) and not hasattr(self.advisory_mutex, "__enter__") else self.advisory_mutex
                try:
                    with mutex:
                        yield
                except BarrierLockUnavailable:
                    raise
                except BarrierError:
                    raise
            else:
                yield

    def _current_lease_unlocked(self) -> Lease | None:
        return self._read_lease_unlocked()

    def status(self) -> dict[str, Any]:
        with self._locked():
            epoch = self._read_epoch_unlocked()
            lease = self._read_lease_unlocked()
            now = _now()
            if lease is None:
                return {"protocol": BARRIER_PROTOCOL, "active": False, "expired": False, "epoch": epoch, "lease": None}
            active = _parse_iso(lease.expires_at) > now
            info = lease.as_dict(include_token=False)
            return {
                "protocol": BARRIER_PROTOCOL,
                "active": active,
                "expired": not active,
                "epoch": epoch,
                "lease": info,
            }

    def acquire(
        self,
        *,
        holder: str,
        ttl_seconds: int = 60,
        reason: str = "",
        required_participants: tuple[str, ...] | list[str] = (),
        block_reads: bool = True,
    ) -> Lease:
        holder = _validate_holder(holder)
        reason = _validate_reason(reason)
        ttl_seconds = _validate_ttl(ttl_seconds)
        required = tuple(dict.fromkeys(_validate_actor(a) for a in required_participants))
        with self._acquire_locked():
            now = _now()
            current_epoch = self._read_epoch_unlocked()
            existing = self._read_lease_unlocked()
            if existing is not None and _parse_iso(existing.expires_at) > now:
                raise BarrierHeld(
                    f"maintenance barrier is already held at epoch {existing.epoch} until {existing.expires_at}"
                )
            new_epoch = current_epoch + 1
            self._write_epoch_unlocked(new_epoch)
            token = secrets.token_hex(24)
            lease = Lease(
                protocol=BARRIER_PROTOCOL,
                barrier_id=uuid.uuid4().hex,
                token=token,
                epoch=new_epoch,
                holder=holder,
                reason=reason,
                acquired_at=_iso(now),
                expires_at=_iso(now + timedelta(seconds=ttl_seconds)),
                ttl_seconds=ttl_seconds,
                block_reads=bool(block_reads),
                required_participants=required,
            )
            self._write_lease_unlocked(lease)
            return lease

    def heartbeat(self, lease: Lease, *, ttl_seconds: int | None = None) -> Lease:
        if not isinstance(lease, Lease):
            raise BarrierError("heartbeat requires a Lease")
        with self._locked():
            current = self._read_lease_unlocked()
            if current is None:
                raise FencedOut("barrier lease is missing or was released")
            if current.epoch != lease.epoch or not hmac.compare_digest(current.token, lease.token):
                raise FencedOut("barrier lease was superseded (fenced out)")
            now = _now()
            if _parse_iso(current.expires_at) <= now:
                raise FencedOut("barrier lease has expired")
            new_ttl = _validate_ttl(ttl_seconds if ttl_seconds is not None else current.ttl_seconds)
            updated = Lease(
                protocol=current.protocol,
                barrier_id=current.barrier_id,
                token=current.token,
                epoch=current.epoch,
                holder=current.holder,
                reason=current.reason,
                acquired_at=current.acquired_at,
                expires_at=_iso(now + timedelta(seconds=new_ttl)),
                ttl_seconds=new_ttl,
                block_reads=current.block_reads,
                required_participants=current.required_participants,
            )
            self._write_lease_unlocked(updated)
            return updated

    def release(self, lease: Lease) -> dict[str, Any]:
        if not isinstance(lease, Lease):
            raise BarrierError("release requires a Lease")
        with self._locked():
            current = self._read_lease_unlocked()
            if current is None:
                raise FencedOut("barrier lease is missing or already released")
            if current.epoch != lease.epoch or not hmac.compare_digest(current.token, lease.token):
                raise FencedOut("barrier lease was superseded (fenced out)")
            self._delete_lease_unlocked()
            return {"protocol": BARRIER_PROTOCOL, "active": False, "epoch": self._read_epoch_unlocked()}

    def _read_participant_unlocked(self, actor_id: str) -> dict[str, Any] | None:
        path = self._participant_path(actor_id)
        st = reject_symlink(path, label="barrier participant file")
        if st is None:
            return None
        raw = read_secure_bytes(path, max_bytes=_MAX_LEASE_FILE, require_private=True, label="barrier participant file")
        data = _strict_json(raw, "barrier participant file")
        if not isinstance(data, dict) or data.get("actor_id") != actor_id:
            raise BarrierError("barrier participant file is malformed")
        return data

    def _write_participant_unlocked(self, actor_id: str, data: dict[str, Any]) -> None:
        path = self._participant_path(actor_id)
        payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
        atomic_replace_private(path, payload, mode=0o600, label="barrier participant file")

    def participant_status(self, actor_id: str) -> dict[str, Any] | None:
        actor_id = _validate_actor(actor_id)
        with self._locked():
            return self._read_participant_unlocked(actor_id)

    def wait_for_participants(
        self,
        lease: Lease,
        actors: tuple[str, ...] | list[str] | None = None,
        *,
        timeout: float = 10.0,
        poll_interval: float = 0.05,
    ) -> dict[str, Any]:
        """Wait until all required participants explicitly acknowledged PAUSED for this lease."""
        if not isinstance(lease, Lease):
            raise BarrierError("wait_for_participants requires a Lease")
        if timeout < 0 or poll_interval <= 0:
            raise BarrierError("timeout and poll_interval must be non-negative/positive")
        required = tuple(_validate_actor(a) for a in (lease.required_participants if actors is None else actors))
        required = tuple(dict.fromkeys(required))
        if not required:
            return {"acknowledged": [], "pending": []}
        deadline = time.monotonic() + timeout
        expected_token_hash = lease.token_sha256()
        while True:
            now = _now()
            pending: list[str] = []
            with self._locked():
                current = self._read_lease_unlocked()
                if current is None or current.epoch != lease.epoch or not hmac.compare_digest(current.token, lease.token):
                    raise FencedOut("barrier lease was superseded while waiting for participants")
                if _parse_iso(current.expires_at) <= now:
                    raise FencedOut("barrier lease expired while waiting for participants")
                for actor in required:
                    data = self._read_participant_unlocked(actor)
                    ok = False
                    if data is not None:
                        try:
                            expires = _parse_iso(str(data.get("expires_at")))
                            ok = (
                                data.get("state") == "PAUSED"
                                and data.get("epoch") == lease.epoch
                                and data.get("barrier_token_sha256") == expected_token_hash
                                and expires > now
                            )
                        except BarrierError:
                            ok = False
                    if not ok:
                        pending.append(actor)
            if not pending:
                return {"acknowledged": list(required), "pending": []}
            if time.monotonic() >= deadline:
                raise BarrierTimeout(f"participants did not acknowledge PAUSED in time: {sorted(pending)}")
            time.sleep(min(poll_interval, max(0.0, deadline - time.monotonic())))

    def assert_snapshot_ready(
        self,
        lease: Lease,
        *,
        require_participants: bool = True,
        expected_pause_ids: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Validate lease and participant pause identities before/after a snapshot.

        Raises ``FencedOut`` for a missing/superseded/expired lease and ``BarrierError`` for
        missing, stale, expired, replaced or mismatched pause acknowledgements.
        """
        if not isinstance(lease, Lease):
            raise BarrierError("assert_snapshot_ready requires a Lease")
        if expected_pause_ids is not None:
            if not isinstance(expected_pause_ids, dict) or any(
                not isinstance(actor, str) or not isinstance(pid, str)
                for actor, pid in expected_pause_ids.items()
            ):
                raise BarrierError("expected_pause_ids must map actor ids to pause ids")
        with self._locked():
            now = _now()
            current = self._read_lease_unlocked()
            if current is None:
                raise FencedOut("barrier lease is missing before snapshot")
            if current.epoch != lease.epoch or not hmac.compare_digest(current.token, lease.token):
                raise FencedOut("barrier lease was superseded before snapshot (fenced out)")
            if _parse_iso(current.expires_at) <= now:
                raise FencedOut("barrier lease expired before snapshot")
            required = current.required_participants
            if require_participants and not required:
                raise BarrierError(
                    "coordinated snapshot requires at least one required participant that paused/acknowledged"
                )
            expected_token_hash = current.token_sha256()
            acknowledged: list[str] = []
            pause_ids: dict[str, str] = {}
            for actor in required:
                data = self._read_participant_unlocked(actor)
                if data is None:
                    raise BarrierError(f"participant {actor} has no pause acknowledgement before snapshot")
                try:
                    expires_at = _parse_iso(str(data.get("expires_at")))
                except BarrierError:
                    raise BarrierError(f"participant {actor} acknowledgement timestamp is malformed") from None
                pause_id = data.get("pause_id")
                if not isinstance(pause_id, str) or _PAUSE_ID_RE.match(pause_id) is None:
                    raise BarrierError(f"participant {actor} acknowledgement has no valid pause id")
                fresh = expires_at > now
                if not (
                    fresh
                    and data.get("state") == "PAUSED"
                    and data.get("epoch") == current.epoch
                    and data.get("barrier_token_sha256") == expected_token_hash
                ):
                    raise BarrierError(
                        f"participant {actor} is not freshly paused/acknowledged for epoch {current.epoch}"
                    )
                acknowledged.append(actor)
                pause_ids[actor] = pause_id
            if expected_pause_ids is not None and pause_ids != expected_pause_ids:
                raise BarrierError("participant pause acknowledgements changed before snapshot")
            return {
                "epoch": current.epoch,
                "required_participants": list(required),
                "acknowledged": acknowledged,
                "pause_ids": pause_ids,
                "validated_at": _iso(now),
            }


class BarrierParticipant:
    """Explicit participant side of the maintenance barrier protocol."""

    def __init__(
        self,
        barrier: MaintenanceBarrier,
        actor_id: str,
        *,
        role: str = "writer",
        ttl_seconds: int = 30,
    ) -> None:
        self.barrier = barrier
        self.actor_id = _validate_actor(actor_id)
        if not isinstance(role, str) or not re.match(r"^[a-z][a-z0-9_-]{0,31}$", role):
            raise BarrierError("participant role is invalid")
        self.role = role
        self.ttl_seconds = _validate_ttl(ttl_seconds)
        self.last_epoch = 0
        self._pause_id: str | None = None
        try:
            self.last_epoch = barrier._read_epoch()
        except BarrierError:
            self.last_epoch = 0

    def _record(
        self,
        *,
        state: str,
        epoch: int,
        token_sha256: str | None,
        now: datetime,
        pause_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "protocol": BARRIER_PROTOCOL,
            "actor_id": self.actor_id,
            "role": self.role,
            "state": state,
            "epoch": epoch,
            "last_observed_epoch": epoch,
            "barrier_token_sha256": token_sha256,
            "pause_id": pause_id,
            "updated_at": _iso(now),
            "expires_at": _iso(now + timedelta(seconds=self.ttl_seconds)),
        }

    def register(self) -> dict[str, Any]:
        with self.barrier._locked():
            epoch = self.barrier._read_epoch_unlocked()
            if epoch < self.last_epoch:
                raise FencedOut("barrier epoch regressed below previously observed epoch")
            self.last_epoch = epoch
            now = _now()
            rec = self._record(state="ACTIVE", epoch=epoch, token_sha256=None, now=now)
            self.barrier._write_participant_unlocked(self.actor_id, rec)
            self._pause_id = None
            return rec

    def heartbeat(self) -> dict[str, Any]:
        with self.barrier._locked():
            epoch = self.barrier._read_epoch_unlocked()
            if epoch < self.last_epoch:
                raise FencedOut("barrier epoch regressed below previously observed epoch")
            self.last_epoch = epoch
            now = _now()
            existing = self.barrier._read_participant_unlocked(self.actor_id)
            state = existing.get("state", "ACTIVE") if existing else "ACTIVE"
            if state == "PAUSED":
                lease = self.barrier._read_lease_unlocked()
                pause_id = existing.get("pause_id") if existing else None
                try:
                    ack_expires = _parse_iso(str(existing.get("expires_at"))) if existing else None
                except BarrierError:
                    ack_expires = None
                if (
                    lease is None
                    or ack_expires is None
                    or ack_expires <= now
                    or _parse_iso(lease.expires_at) <= now
                    or not isinstance(pause_id, str)
                    or _PAUSE_ID_RE.match(pause_id) is None
                    or self._pause_id is None
                    or not hmac.compare_digest(self._pause_id, pause_id)
                    or existing.get("epoch") != lease.epoch
                    or existing.get("barrier_token_sha256") != lease.token_sha256()
                ):
                    raise FencedOut("paused acknowledgement is expired, replaced or fenced out")
                rec = self._record(
                    state="PAUSED",
                    epoch=lease.epoch,
                    token_sha256=lease.token_sha256(),
                    now=now,
                    pause_id=pause_id,
                )
            else:
                token_hash = existing.get("barrier_token_sha256") if existing else None
                observed = max(epoch, int(existing.get("epoch", 0)) if existing else epoch)
                rec = self._record(state=str(state), epoch=observed, token_sha256=token_hash, now=now)
                self._pause_id = None
            self.barrier._write_participant_unlocked(self.actor_id, rec)
            return rec

    def _active_lease_or_none(self) -> Lease | None:
        with self.barrier._locked():
            epoch = self.barrier._read_epoch_unlocked()
            if epoch < self.last_epoch:
                raise FencedOut("barrier epoch regressed below previously observed epoch")
            lease = self.barrier._read_lease_unlocked()
            now = _now()
            if lease is None or _parse_iso(lease.expires_at) <= now:
                return None
            return lease

    def check_write(self) -> None:
        """Refuse new writes while an active maintenance barrier exists."""
        lease = self._active_lease_or_none()
        if lease is not None:
            raise MaintenanceActive(f"maintenance barrier active at epoch {lease.epoch}; new writes are paused")

    def check_read(self) -> None:
        """Refuse reads too when the active lease requested block_reads."""
        lease = self._active_lease_or_none()
        if lease is not None and lease.block_reads:
            raise MaintenanceActive(f"maintenance barrier active at epoch {lease.epoch}; new reads are paused")

    def ack_pause(self, lease: Lease) -> dict[str, Any]:
        """Acknowledge that this participant drained and stopped new operations for ``lease``."""
        if not isinstance(lease, Lease):
            raise BarrierError("ack_pause requires a Lease")
        with self.barrier._locked():
            current = self.barrier._read_lease_unlocked()
            if current is None or current.epoch != lease.epoch or not hmac.compare_digest(current.token, lease.token):
                raise FencedOut("cannot acknowledge a lease that is not current")
            now = _now()
            if _parse_iso(current.expires_at) <= now:
                raise FencedOut("cannot acknowledge an expired lease")
            self.last_epoch = max(self.last_epoch, current.epoch)
            pause_id = secrets.token_hex(16)
            rec = self._record(
                state="PAUSED",
                epoch=current.epoch,
                token_sha256=current.token_sha256(),
                now=now,
                pause_id=pause_id,
            )
            self.barrier._write_participant_unlocked(self.actor_id, rec)
            self._pause_id = pause_id
            return rec

    def resume(self) -> dict[str, Any]:
        """Resume new operations after the barrier is released; refuses while a lease is active."""
        with self.barrier._locked():
            now = _now()
            epoch = self.barrier._read_epoch_unlocked()
            if epoch < self.last_epoch:
                raise FencedOut("barrier epoch regressed below previously observed epoch")
            lease = self.barrier._read_lease_unlocked()
            if lease is not None and _parse_iso(lease.expires_at) > now and lease.holder != self.actor_id:
                raise MaintenanceActive(f"cannot resume while maintenance barrier is active at epoch {lease.epoch}")
            self.last_epoch = max(self.last_epoch, epoch)
            rec = self._record(state="ACTIVE", epoch=self.last_epoch, token_sha256=None, now=now)
            self.barrier._write_participant_unlocked(self.actor_id, rec)
            self._pause_id = None
            return rec
