"""Opt-in disposable TDengine logical dump → encrypted archive → fresh restore drill (G3 component only).

Run when Docker has the pinned image already cached:
  FACTORIX_TD_RECOVERY_DRILL=1 python3 -B -m unittest discover -s tests/recovery -p test_tdengine_encrypted_restore_drill.py -v

Never pulls images, touches existing stacks, publishes ports or sets production restore guards.
Proves one synthetic DB's native taosdump → authenticated partial archive → verified extracted bytes
→ separate fresh same-image engine restore. Not coordinated writer fencing, multi-DB or resume proof.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import select
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from tools.recovery import cli as recovery_cli
from tools.recovery.archive import verify_archive
from tools.recovery.docker_ops import assert_synthetic_container
from tools.recovery.keys import generate_key_file, load_key_source

ROOT = Path(__file__).resolve().parents[2]
IMAGE_ALIAS = "factorix-deps/tdengine:3.4.3.9-7adea6c9"
IMAGE_SOURCE_TAG = "tdengine/tsdb:3.4.3.9"
VERSION_TOKEN_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,4}(?:[-+._][A-Za-z0-9.-]{1,24})?$")
IMAGE_ID = "sha256:64d21eefac884e0e592dac6d594b5f1ea8671f5e7d2c597e86ccedb1e0f351bf"
IMAGE_INDEX_ID = "sha256:7adea6c93115e98b5097f919fab542c9f924eb76527fdc7dc89524c6a54c8f30"
TEST_LABEL = "factorix.recovery.test"
RUN_LABEL = "factorix.recovery.run"
DRILL_ENV = "FACTORIX_TD_RECOVERY_DRILL"
PRE = "fxrec-test-td"
MAX_TRANSPORT = 2 * 1024 * 1024
MAX_FILES = 128
MAX_PAYLOAD = 1024 * 1024
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,90}$")
PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$")
DB_RE = re.compile(r"^fxrec_[a-z0-9][a-z0-9_]{3,63}$")
SYSTEM_DBS = {"information_schema", "performance_schema"}
# Only for this newly created, identity-verified official fixture; taosKeeper may create `log`.
FRESH_TARGET_ALLOWED_DBS = SYSTEM_DBS | {"log"}


class DrillError(Exception):
    pass


def _docker(args: list[str], *, timeout: float = 45.0,
            data: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    # Never echo stderr from Docker: it may contain fixture/environment details.
    cp = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=timeout, check=False)
    if check and cp.returncode != 0:
        raise DrillError(f"docker {args[0] if args else 'inspect'} failed (rc={cp.returncode})")
    return cp


def _inspect(kind: str, name: str) -> dict[str, Any] | None:
    if not NAME_RE.fullmatch(name):
        raise DrillError("invalid drill object name")
    cp = _docker([kind, "inspect", name], check=False)
    if cp.returncode != 0:
        low = cp.stderr.decode("utf-8", "replace").lower()
        if "no such" in low or "not found" in low:
            return None
        raise DrillError("docker inspect could not confirm presence or absence")
    try:
        parsed = json.loads(cp.stdout.decode("utf-8"))
        if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
            return parsed[0]
    except (ValueError, UnicodeError):
        pass
    raise DrillError("docker inspect response was unexpected")


def _matches_owned(kind: str, entry: dict[str, str | None], run_id: str) -> dict[str, Any] | None:
    # Volume inspect/remove endpoints resolve only the name, so verify by name and compare ID.
    ref = entry["name"]
    if not isinstance(ref, str):
        raise DrillError("missing owned object name")
    value = _inspect(kind, ref)
    if value is None:
        return None
    actual_name = str(value.get("Name") or "")
    if kind == "container":
        actual_name = actual_name.lstrip("/")
    labels = (((value.get("Config") or {}).get("Labels")) if kind == "container" else value.get("Labels")) or {}
    actual_id = str(value.get("Id") or "")
    if (labels.get(TEST_LABEL) != "true" or labels.get(RUN_LABEL) != run_id
            or actual_name != entry["name"]):
        return None
    if kind == "volume":
        # Docker volume inspect exposes no Id; accepted ownership is exact unique name + labels.
        if entry.get("id") and actual_id and entry["id"] != actual_id:
            return None
    else:
        if (not re.fullmatch(r"[a-f0-9]{64}", actual_id)
                or (entry.get("id") not in (None, "") and actual_id != entry["id"])):
            return None
    return value


def _cleanup(created: dict[str, list[dict[str, str | None]]], run_id: str) -> list[str]:
    leftovers: list[str] = []
    for kind in ("container", "network", "volume"):
        for entry in reversed(created.get(kind, [])):
            name = str(entry.get("name") or "unknown")
            try:
                value = _matches_owned(kind, entry, run_id)
                if value is None:
                    if _inspect(kind, name) is not None:
                        leftovers.append(f"{kind}:{name}")
                    continue
                if kind == "container":
                    _docker(["container", "rm", "--force", str(value["Id"])], check=False)
                else:
                    # Resolve only the already ID+label+name verified object for volume/network rm.
                    _docker([kind, "rm", name], check=False)
                if _inspect(kind, name) is not None:
                    leftovers.append(f"{kind}:{name}")
            except DrillError:
                leftovers.append(f"{kind}:{name}")
    for kind, args in (("container", ["ps", "-aq"]), ("volume", ["volume", "ls", "-q"]),
                       ("network", ["network", "ls", "-q"])):
        try:
            cp = _docker([*args, "--filter", f"label={RUN_LABEL}={run_id}"], timeout=20)
            found = cp.stdout.decode("ascii", "strict").split()
            if found:
                leftovers.extend(f"{kind}:residual-label" for _ in found)
        except Exception:
            leftovers.append(f"{kind}:inventory-failed")
    return sorted(set(leftovers))


def _pwd() -> str:
    while True:
        value = secrets.token_urlsafe(32)
        if any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value):
            return value


def _rest(cname: str, sql: str, *, password: str, timeout: float = 18.0) -> dict[str, Any]:
    if "\n" in sql or "\r" in sql or sql.count("'") % 2:
        raise DrillError("invalid synthetic SQL")
    sq = sql.replace("\\", "\\\\").replace('"', '\\"')
    pw = password.replace("\\", "\\\\").replace('"', '\\"')
    cfg = ('url = "http://127.0.0.1:6041/rest/sql"\n'
           f'user = "root:{pw}"\ndata = "{sq}"\nheader = "Content-Type: text/plain"\n')
    cp = subprocess.run(
        ["docker", "exec", "-i", cname, "curl", "--silent", "--show-error", "--fail",
         "--config", "-", "--max-time", str(max(1, int(timeout) - 2))],
        input=cfg.encode("utf-8"), capture_output=True, timeout=timeout, check=False,
    )
    if cp.returncode != 0:
        raise DrillError(f"loopback REST transport failed (rc={cp.returncode})")
    try:
        result = json.loads(cp.stdout.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, UnicodeError):
        raise DrillError("loopback REST response was not JSON") from None


def _sql(cname: str, sql: str, password: str) -> dict[str, Any]:
    result = _rest(cname, sql, password=password)
    if result.get("code") != 0:
        raise DrillError(f"authenticated synthetic SQL rejected (code={result.get('code')})")
    return result


def _rows(result: dict[str, Any], columns: list[str]) -> list[list[Any]]:
    if [c[0] for c in (result.get("column_meta") or [])] != columns:
        raise DrillError("REST columns do not match expected schema")
    data = result.get("data") or []
    if not isinstance(data, list):
        raise DrillError("REST rows are not a list")
    return data


def _observed_server_version(container_id: str, password: str) -> str:
    result = _rest(container_id, "SELECT SERVER_VERSION()", password=password)
    if result.get("code") != 0:
        raise DrillError("authenticated engine version probe was rejected")
    data = result.get("data") or []
    for row in data:
        if not isinstance(row, list):
            continue
        for cell in row:
            if isinstance(cell, str) and len(cell) <= 64 and VERSION_TOKEN_RE.fullmatch(cell.strip()):
                return cell.strip()
    return "unrecognized"


def _ready(cname: str, password: str, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            result = _rest(cname, "SELECT 1", password=password)
            if result.get("code") == 0 and result.get("data") == [[1]]:
                info = _inspect("container", cname)
                if info and re.fullmatch(r"[a-f0-9]{64}", str(info.get("Id") or "")) and (info.get("State") or {}).get("Running"):
                    return
        except (subprocess.TimeoutExpired, DrillError):
            pass
        if time.monotonic() >= deadline:
            raise DrillError("synthetic TDengine did not become authenticated SQL-ready")
        time.sleep(1.0)


def _check_container(info: dict[str, Any], run_id: str, expected_name: str | None = None) -> None:
    if not re.fullmatch(r"[a-f0-9]{64}", str(info.get("Id") or "")):
        raise DrillError("invalid drill container ID")
    name = str(info.get("Name") or "").lstrip("/")
    if not NAME_RE.fullmatch(name) or (expected_name is not None and name != expected_name):
        raise DrillError("invalid drill container name")
    cfg = info.get("Config") or {}
    labels = cfg.get("Labels") or {}
    if labels.get(TEST_LABEL) != "true" or labels.get(RUN_LABEL) != run_id:
        raise DrillError("drill container labels mismatch")
    if info.get("Image") != IMAGE_ID:
        raise DrillError("drill image does not match verified pinned manifest ID")
    hc = info.get("HostConfig") or {}
    if hc.get("Privileged") is not False or hc.get("RestartPolicy", {}).get("Name", "no") != "no":
        raise DrillError("drill container privilege/restart settings mismatch")
    if hc.get("CapDrop") != ["ALL"] or "no-new-privileges:true" not in (hc.get("SecurityOpt") or []):
        raise DrillError("drill container isolation flags mismatch")
    if hc.get("PublishAllPorts") or any(bool(v) for v in (hc.get("PortBindings") or {}).values()):
        raise DrillError("drill container must not publish ports")
    if hc.get("Binds"):
        raise DrillError("drill container must not mount host binds")
    if hc.get("Tmpfs"):
        raise DrillError("unexpected tmpfs on drill container")
    mounts = info.get("Mounts") or []
    if {m.get("Destination") for m in mounts} != {"/var/lib/taos", "/var/log/taos"}:
        raise DrillError("drill mount destinations mismatch")
    if any(m.get("Type") != "volume" for m in mounts):
        raise DrillError("drill container mounts must be named volumes")
    nets = (info.get("NetworkSettings") or {}).get("Networks") or {}
    if len(nets) != 1:
        raise DrillError("drill container must use exactly one owned network")


def _check_network(name: str, run_id: str, container_ids: set[str]) -> None:
    value = _inspect("network", name)
    if value is None:
        raise DrillError("owned network missing")
    labels = value.get("Labels") or {}
    if labels.get(TEST_LABEL) != "true" or labels.get(RUN_LABEL) != run_id:
        raise DrillError("drill network labels mismatch")
    if value.get("Internal") is not True or value.get("Driver") != "bridge":
        raise DrillError("drill network must be an internal bridge")
    if {cid for cid in (value.get("Containers") or {})} != container_ids:
        raise DrillError("drill network members mismatch")


def _mount_map(info: dict[str, Any]) -> dict[str, str]:
    mounts = info.get("Mounts") or []
    if len(mounts) != 2 or any(m.get("Type") != "volume" for m in mounts):
        raise DrillError("drill container must have exactly two named volume mounts")
    result = {m.get("Destination"): m.get("Name") for m in mounts}
    if set(result) != {"/var/lib/taos", "/var/log/taos"} or any(not isinstance(v, str) or not NAME_RE.fullmatch(v) for v in result.values()):
        raise DrillError("drill mount volume identity mismatch")
    return result


def _fresh_owned_container(container_id: str, expected_name: str, run_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{64}", container_id):
        raise DrillError("invalid container reference")
    info = _inspect("container", container_id)
    if info is None or info.get("Id") != container_id:
        raise DrillError("owned container identity changed or disappeared")
    _check_container(info, run_id, expected_name)
    return info


def _assert_restore_target_guard(*, source_id: str, target_info: dict[str, Any], target_id: str,
                                 run_id: str, source_mounts: dict[str, str],
                                 target_mounts: dict[str, str], target_password: str,
                                 fixture_database: str) -> None:
    if not source_id or not target_id or source_id == target_id:
        raise DrillError("source container can never be restore target")
    if not DB_RE.fullmatch(fixture_database):
        raise DrillError("invalid fixture database name for target guard")
    if target_info.get("Id") != target_id:
        raise DrillError("restore target identity mismatch")
    _check_container(target_info, run_id)
    if set(source_mounts.values()) & set(target_mounts.values()):
        raise DrillError("source and restore target must not share any named volume")
    names = _rows(_sql(target_id, (
        "SELECT name FROM information_schema.ins_databases ORDER BY name"
    ), target_password), ["name"])
    lowered = {str(row[0]).lower() for row in names}
    vendor_log_present = "log" in lowered
    fixture_present = fixture_database.lower() in lowered
    other_count = len(lowered - FRESH_TARGET_ALLOWED_DBS - {fixture_database.lower()})
    if other_count:
        raise DrillError(
            f"restore target is not fresh (unexpected_database_count={other_count}, "
            f"vendor_log_present={str(vendor_log_present).lower()})"
        )
    if fixture_present:
        raise DrillError(
            f"restore target is not fresh (fixture_database_present=true, "
            f"vendor_log_present={str(vendor_log_present).lower()})"
        )


def _check_restore_stage_private(container_id: str, paths: list[str]) -> None:
    id_cp = _docker(["exec", container_id, "id", "-u"], timeout=10)
    tool_uid = id_cp.stdout.decode("ascii", "strict").strip()
    if not tool_uid.isdigit():
        raise DrillError("could not observe target tool UID")
    for path in paths:
        stat_cp = _docker(["exec", container_id, "stat", "-c", "%a %u", path], timeout=10)
        fields = stat_cp.stdout.decode("ascii", "strict").strip().split()
        if fields != ["700", tool_uid]:
            raise DrillError("target staging directory is not private 0700 owned by tool UID")
        if _docker(["exec", container_id, "test", "-w", path], timeout=10, check=False).returncode != 0:
            raise DrillError("target staging directory is not writable by tool user")


def _vendor_diagnostics(text: str) -> str:
    low = text.lower()
    classes = [name for needle, name in (
        ("no database", "no_database"),
        ("failed to open", "failed_to_open"),
        ("read file failed", "read_file_failed"),
        ("checkpoint disabled", "checkpoint_disabled"),
        ("permission denied", "permission_denied"),
        ("not found", "not_found"),
    ) if needle in low]
    codes = sorted(set(re.findall(r"0x[0-9a-f]{8}", low)))[:8]
    return f"classes={classes} codes={codes}"


def _pty_tool(cname: str, args: list[str], password: str, timeout: float = 110.0) -> str:
    import termios

    master, slave = os.openpty()
    attrs = termios.tcgetattr(slave)
    attrs[3] &= ~termios.ECHO
    termios.tcsetattr(slave, termios.TCSANOW, attrs)
    proc = subprocess.Popen(
        ["docker", "exec", "-it", cname, "taosdump", "-p", *args],
        stdin=slave, stdout=slave, stderr=slave, close_fds=True,
    )
    os.close(slave)
    output = bytearray()
    sent = False
    timed_out = False
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            readable, _, _ = select.select([master], [], [], 0.25)
            if readable:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    # Linux PTY master reports EIO once all slave handles close.
                    break
                if not chunk:
                    break
                if len(output) + len(chunk) > 256 * 1024:
                    raise DrillError("vendor tool output exceeded bound")
                output.extend(chunk)
                if not sent and b"password" in output.lower():
                    os.write(master, (password + "\n").encode("ascii"))
                    sent = True
                continue
            if proc.poll() is not None:
                break
        else:
            timed_out = True
        if not timed_out and proc.poll() is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
            else:
                try:
                    proc.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    timed_out = True
        rc = proc.poll()
    finally:
        os.close(master)
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    text = output.decode("utf-8", "replace")
    if timed_out:
        raise DrillError("vendor tool exceeded deadline")
    if not sent or rc != 0:
        raise DrillError(f"vendor tool failed (rc={rc}, prompt_sent={sent}, {_vendor_diagnostics(text)})")
    return text


def _snapshot(cname: str, db: str, password: str) -> dict[str, Any]:
    count = _rows(_sql(cname, f"SELECT COUNT(*) FROM {db}.meters", password), ["count(*)"])
    rows = _rows(_sql(cname, (
        f"SELECT CAST(ts AS BIGINT) AS ts_ms, val, status, event_uid, site, device "
        f"FROM {db}.meters ORDER BY ts_ms, device"
    ), password), ["ts_ms", "val", "status", "event_uid", "site", "device"])
    desc = _rows(_sql(cname, f"DESCRIBE {db}.meters", password),
                 ["field", "type", "length", "note", "encode", "compress", "level"])
    tables = _rows(_sql(cname, (
        "SELECT table_name, stable_name FROM information_schema.ins_tables "
        f"WHERE db_name='{db}' ORDER BY table_name"
    ), password), ["table_name", "stable_name"])
    dbs = _rows(_sql(cname, (
        f"SELECT name FROM information_schema.ins_databases WHERE name='{db}' ORDER BY name"
    ), password), ["name"])
    return {"count": count, "rows": rows, "describe": desc, "tables": tables, "database": dbs}


def _check_schema(snap: dict[str, Any], db: str) -> None:
    expected_schema = [
        ["ts", "TIMESTAMP", ""],
        ["val", "DOUBLE", ""],
        ["status", "INT", ""],
        ["event_uid", "VARCHAR", ""],
        ["site", "VARCHAR", "TAG"],
        ["device", "VARCHAR", "TAG"],
    ]
    actual_schema = [[row[0], row[1], row[3]] for row in snap["describe"]]
    if actual_schema != expected_schema:
        raise DrillError("stable schema fields/types/tags did not match expected typed schema")
    if snap["tables"] != [["d1", "meters"], ["d2", "meters"]]:
        raise DrillError("two child tables with expected stable parent were not observed")
    if snap["database"] != [[db]]:
        raise DrillError("database identity did not match expected fixture")


def _seed(cname: str, db: str, password: str, now_ms: int) -> dict[str, Any]:
    _sql(cname, f"CREATE DATABASE {db} PRECISION 'ms'", password)
    _sql(cname, (
        f"CREATE STABLE {db}.meters (ts TIMESTAMP, val DOUBLE, status INT, event_uid VARCHAR(64)) "
        "TAGS (site VARCHAR(32), device VARCHAR(32))"
    ), password)
    expected = [
        [now_ms, 12.5, 1, "ev-0001", "plant-a", "sensor-1"],
        [now_ms, 120.125, 1, "ev-1001", "plant-b", "sensor-2"],
        [now_ms + 1000, -3.25, 2, "ev-0002", "plant-a", "sensor-1"],
        [now_ms + 2500, None, 0, "ev-0003", "plant-a", "sensor-1"],
        [now_ms + 3500, 0.5, 3, "ev-1002", "plant-b", "sensor-2"],
    ]
    statements = [
        f"INSERT INTO {db}.d1 USING {db}.meters TAGS ('plant-a', 'sensor-1') VALUES "
        f"({now_ms}, 12.5, 1, 'ev-0001') ({now_ms + 1000}, -3.25, 2, 'ev-0002') "
        f"({now_ms + 2500}, NULL, 0, 'ev-0003')",
        f"INSERT INTO {db}.d2 USING {db}.meters TAGS ('plant-b', 'sensor-2') VALUES "
        f"({now_ms}, 120.125, 1, 'ev-1001') ({now_ms + 3500}, 0.5, 3, 'ev-1002')",
    ]
    for stmt in statements:
        _sql(cname, stmt, password)
    snap = _snapshot(cname, db, password)
    if snap["rows"] != expected or snap["count"] != [[5]]:
        raise DrillError("seeded typed rows did not match")
    _check_schema(snap, db)
    return snap


def _bounded_tar_stream(cname: str, remote: str, db: str, timeout: float = 45.0) -> bytes:
    proc = subprocess.Popen(
        ["docker", "exec", cname, "tar", "-C", remote, "-cf", "-", db],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    os.set_blocking(fd, False)
    buf = bytearray()
    deadline = time.monotonic() + timeout
    try:
        while True:
            if time.monotonic() >= deadline:
                raise DrillError("dump transport exceeded deadline")
            readable, _, _ = select.select([fd], [], [], 0.25)
            chunk: bytes | None = None
            if readable:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    chunk = None
            elif proc.poll() is not None:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    chunk = b""
            if chunk == b"":
                break
            if chunk:
                if len(buf) + len(chunk) > MAX_TRANSPORT:
                    raise DrillError("dump transport exceeds bound while streaming")
                buf.extend(chunk)
        remaining = max(0.1, min(5.0, deadline - time.monotonic()))
        try:
            rc = proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise DrillError("dump transport did not terminate") from None
        if rc != 0:
            raise DrillError(f"dump transport failed (rc={rc})")
        return bytes(buf)
    finally:
        proc.stdout.close()
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


def _capture(cname: str, remote: str, db: str) -> dict[str, bytes]:
    payload = _bounded_tar_stream(cname, remote, db)
    result: dict[str, bytes] = {}
    seen: set[str] = set()
    total = 0
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as tar:
        members = tar.getmembers()
        if len(members) > MAX_FILES:
            raise DrillError("dump member count exceeds bound")
        for m in members:
            if not isinstance(m.name, str) or not m.name or m.name.startswith(("/", "./", "../")):
                raise DrillError("unexpected dump archive member name")
            name = m.name[:-1] if m.name.endswith("/") else m.name
            if name in seen:
                raise DrillError("duplicate dump archive member")
            seen.add(name)
            if name == db:
                if not m.isdir():
                    raise DrillError("dump root is not a directory member")
                continue
            if not name.startswith(db + "/") or not (m.isdir() or m.isreg()):
                raise DrillError("unexpected dump archive member type or path")
            rel = name[len(db) + 1:]
            parts = rel.split("/")
            if not rel or any(not PART_RE.fullmatch(p) for p in parts):
                raise DrillError("unsafe dump member path")
            if m.isdir():
                continue
            suffix = parts[-1].rsplit(".", 1)[-1] if "." in parts[-1] else ""
            if rel != "backup_complete.flag" and suffix not in ("sql", "csv", "dat"):
                raise DrillError("unexpected file type in native dump")
            if rel in result:
                raise DrillError("duplicate dump file member")
            body = tar.extractfile(m)
            if body is None or m.size < 0:
                raise DrillError("dump file payload missing")
            blob = body.read(MAX_TRANSPORT)
            if len(blob) != m.size or total + len(blob) > MAX_PAYLOAD:
                raise DrillError("dump payload exceeds bound")
            total += len(blob)
            result[rel] = blob
    if not result.get("db.sql") or result.get("backup_complete.flag") != b"":
        raise DrillError("dump lacks complete marker or non-empty db.sql")
    if not any(rel.endswith(".dat") and blob for rel, blob in result.items()):
        raise DrillError("dump lacks non-empty native data files")
    return result


def _stage(work: Path, db: str, files: dict[str, bytes]) -> Path:
    root = work / "dump"
    base = root / db
    os.mkdir(root, 0o700)
    os.mkdir(base, 0o700)
    for rel, blob in sorted(files.items()):
        parent = base
        for part in rel.split("/")[:-1]:
            parent = parent / part
            if not parent.exists():
                os.mkdir(parent, 0o700)
        dst = parent / rel.split("/")[-1]
        with open(dst, "xb") as fh:
            fh.write(blob)
        os.chmod(dst, 0o600)
    return root


def _tar_bytes(files: dict[str, bytes], db: str) -> bytes:
    buf = io.BytesIO()
    now = int(time.time())
    directories = {db}
    for rel in files:
        parts = rel.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            directories.add("/".join([db, *parts[:i]]))
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for directory in sorted(directories, key=lambda p: (p.count("/"), p)):
            info = tarfile.TarInfo(name=directory + "/")
            info.type = tarfile.DIRTYPE
            info.mode = 0o700
            info.size = 0
            info.mtime = now
            tar.addfile(info)
        for rel, blob in sorted(files.items()):
            info = tarfile.TarInfo(name=f"{db}/{rel}")
            info.type = tarfile.REGTYPE
            info.size = len(blob)
            info.mode = 0o600
            info.mtime = now
            tar.addfile(info, io.BytesIO(blob))
    return buf.getvalue()


def _cli(argv: list[str]) -> tuple[int, dict[str, Any] | None]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = recovery_cli.main(argv)
    text = out.getvalue()
    if rc != 0:
        return rc, None
    try:
        value = json.loads(text)
        return rc, value if isinstance(value, dict) else None
    except ValueError:
        return rc, None


class TdengineEncryptedRestoreDrill(unittest.TestCase):
    def _verify_image_lock(self) -> None:
        lock_path = ROOT / "infrastructure" / "distribution" / "image-lock.json"
        try:
            doc = json.loads(lock_path.read_text(encoding="utf-8"))
            td = doc["images"]["tdengine"]
        except (OSError, ValueError, KeyError, TypeError):
            raise DrillError("could not read authoritative TDengine image pin metadata") from None
        if (td.get("source") != IMAGE_SOURCE_TAG or td.get("alias") != IMAGE_ALIAS
                or td.get("image_id") != IMAGE_INDEX_ID or td.get("manifest_digest") != IMAGE_ID):
            raise DrillError("image-lock TDengine source/alias/index/manifest pin mismatch")

    def _host_image_id(self) -> str:
        cp = _docker(["image", "inspect", "--format", "{{.Id}} {{.Os}}/{{.Architecture}}", IMAGE_ALIAS], timeout=30)
        parts = cp.stdout.decode("ascii", "strict").strip().split()
        if parts != [IMAGE_ID, "linux/amd64"]:
            raise DrillError("host cached image differs from verified linux/amd64 manifest ID")
        return parts[0]

    def _new_entry(self, created: dict[str, list[dict[str, str | None]]], kind: str, name: str) -> dict[str, str | None]:
        entry: dict[str, str | None] = {"name": name, "id": None}
        created[kind].append(entry)
        return entry

    def _bind_created_id(self, kind: str, entry: dict[str, str | None], run_id: str) -> None:
        value = _matches_owned(kind, entry, run_id)
        if value is None:
            raise DrillError(f"newly created {kind} is not verifiably owned")
        actual_id = str(value.get("Id") or "")
        if kind == "volume" and not actual_id:
            entry["id"] = None
            return
        if not re.fullmatch(r"[a-f0-9]{64}", actual_id):
            raise DrillError(f"newly created {kind} ID is invalid")
        entry["id"] = actual_id

    def _launch(self, name: str, network: str, data_vol: str, log_vol: str,
                fqdn: str, password: str, run_id: str, work: Path,
                created: dict[str, list[dict[str, str | None]]]) -> str:
        env_file = work / f"env-{fqdn}.txt"
        try:
            with open(env_file, "x") as fh:
                fh.write(f"TAOS_FQDN={fqdn}\nTAOS_ROOT_PASSWORD={password}\n")
            os.chmod(env_file, 0o600)
            entry = self._new_entry(created, "container", name)
            cp = _docker([
                "run", "--detach", "--name", name, "--pull", "never",
                "--label", f"{TEST_LABEL}=true", "--label", f"{RUN_LABEL}={run_id}",
                "--network", network, "--hostname", fqdn,
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                "--env-file", str(env_file),
                "--mount", f"type=volume,source={data_vol},target=/var/lib/taos",
                "--mount", f"type=volume,source={log_vol},target=/var/log/taos",
                IMAGE_ID,
            ], timeout=40)
            cid = cp.stdout.decode("ascii", "strict").strip()
            if not re.fullmatch(r"[a-f0-9]{64}", cid):
                raise DrillError("created container ID invalid")
            entry["id"] = cid
            assert_synthetic_container(name, run_id=run_id)
            return cid
        finally:
            try:
                env_file.unlink()
            except FileNotFoundError:
                pass

    @unittest.skipUnless(os.environ.get(DRILL_ENV) == "1",
                         "set FACTORIX_TD_RECOVERY_DRILL=1 on isolated host runner")
    def test_native_logical_dump_encrypted_archive_verified_extract_fresh_engine_restore(self) -> None:
        run_id = secrets.token_hex(4)
        db = f"fxrec_src_{run_id}"
        if not DB_RE.fullmatch(db):
            raise DrillError("database name invalid")
        names = {}
        for kind in ("net", "src", "dst", "v-src-data", "v-src-log", "v-dst-data", "v-dst-log"):
            value = f"{PRE}-{kind}-{run_id}"
            if not NAME_RE.fullmatch(value):
                raise DrillError("generated drill name invalid")
            names[kind] = value
        for kind, key in (("network", "net"), ("container", "src"), ("container", "dst"),
                          ("volume", "v-src-data"), ("volume", "v-src-log"),
                          ("volume", "v-dst-data"), ("volume", "v-dst-log")):
            if _inspect(kind, names[key]) is not None:
                raise DrillError(f"refusing pre-existing {kind}")
        self._verify_image_lock()
        image_id = self._host_image_id()
        created: dict[str, list[dict[str, str | None]]] = {"network": [], "container": [], "volume": []}
        phase = "setup"
        receipt: dict[str, Any] | None = None
        try:
            with tempfile.TemporaryDirectory(prefix="fxrec-td-drill-") as work_s:
                work = Path(work_s)
                os.chmod(work, 0o700)
                phase = "create-network"
                net_entry = self._new_entry(created, "network", names["net"])
                _docker(["network", "create", "--internal", "--label", f"{TEST_LABEL}=true",
                         "--label", f"{RUN_LABEL}={run_id}", names["net"]], timeout=30)
                self._bind_created_id("network", net_entry, run_id)
                phase = "create-volumes"
                for key in ("v-src-data", "v-src-log", "v-dst-data", "v-dst-log"):
                    vol_entry = self._new_entry(created, "volume", names[key])
                    _docker(["volume", "create", "--label", f"{TEST_LABEL}=true",
                             "--label", f"{RUN_LABEL}={run_id}", names[key]], timeout=30)
                    self._bind_created_id("volume", vol_entry, run_id)
                phase = "create-engines"
                src_pw, dst_pw, wrong_pw = _pwd(), _pwd(), _pwd()
                self.assertEqual(len({src_pw, dst_pw, wrong_pw}), 3)
                src_cid = self._launch(names["src"], names["net"], names["v-src-data"],
                                       names["v-src-log"], f"fx-src-{run_id}.test",
                                       src_pw, run_id, work, created)
                dst_cid = self._launch(names["dst"], names["net"], names["v-dst-data"],
                                       names["v-dst-log"], f"fx-dst-{run_id}.test",
                                       dst_pw, run_id, work, created)
                self.assertNotEqual(src_cid, dst_cid)
                _check_network(names["net"], run_id, {src_cid, dst_cid})
                phase = "engine-safety"
                src_info = _fresh_owned_container(src_cid, names["src"], run_id)
                dst_info = _fresh_owned_container(dst_cid, names["dst"], run_id)
                src_mounts = _mount_map(src_info)
                dst_mounts = _mount_map(dst_info)
                expected_src_mounts = {"/var/lib/taos": names["v-src-data"], "/var/log/taos": names["v-src-log"]}
                expected_dst_mounts = {"/var/lib/taos": names["v-dst-data"], "/var/log/taos": names["v-dst-log"]}
                if src_mounts != expected_src_mounts or dst_mounts != expected_dst_mounts:
                    raise DrillError("source/target exact named volume mount mismatch")
                all_volumes = list(src_mounts.values()) + list(dst_mounts.values())
                if len(set(all_volumes)) != 4:
                    raise DrillError("source/target named volumes must all be distinct")
                _ready(src_cid, src_pw)
                _ready(dst_cid, dst_pw)
                observed_src_version = _observed_server_version(src_cid, src_pw)
                observed_dst_version = _observed_server_version(dst_cid, dst_pw)
                if ("unrecognized" not in (observed_src_version, observed_dst_version)
                        and observed_src_version != observed_dst_version):
                    raise DrillError("owned source/target reported different parsed engine versions")
                if _rest(src_cid, "SELECT 1", password=wrong_pw).get("code") == 0:
                    raise DrillError("wrong synthetic credential was accepted")
                phase = "target-guard-pre-seed"
                _assert_restore_target_guard(
                    source_id=src_cid, target_info=dst_info, target_id=dst_cid, run_id=run_id,
                    source_mounts=src_mounts, target_mounts=dst_mounts, target_password=dst_pw,
                    fixture_database=db,
                )
                with self.assertRaisesRegex(DrillError, "source container can never be restore target"):
                    _assert_restore_target_guard(
                        source_id=src_cid, target_info=src_info, target_id=src_cid, run_id=run_id,
                        source_mounts=src_mounts, target_mounts=src_mounts, target_password=src_pw,
                        fixture_database=db,
                    )
                phase = "seed"
                now_ms = int(time.time() * 1000) - 10000
                before = _seed(src_cid, db, src_pw, now_ms)
                phase = "dump"
                remote_dump = f"/tmp/fxrec-dump-{run_id}"
                _docker(["exec", src_cid, "mkdir", "-m", "700", remote_dump], timeout=20)
                dump_out = _pty_tool(src_cid, ["-D", db, "-o", remote_dump], src_pw)
                if "SUCCESS (BACKUP)" not in dump_out or "failed=0" not in dump_out:
                    raise DrillError("vendor dump did not report success without failures")
                files = _capture(src_cid, remote_dump, db)
                original = {rel: hashlib.sha256(blob).hexdigest() for rel, blob in files.items()}
                phase = "archive"
                dump_root = _stage(work, db, files)
                key_path, wrong_key = work / "key.hex", work / "wrong-key.hex"
                generate_key_file(key_path)
                generate_key_file(wrong_key)
                archive = work / "td-logical-drill.fxr"
                rc, backed = _cli([
                    "backup", "--archive", str(archive), "--key-file", str(key_path),
                    "--tdengine-dump-dir", str(dump_root), "--tdengine-database", db, "--drill-subset",
                ])
                if (rc != 0 or not backed or backed.get("status") != "ok"
                        or backed.get("manifest", {}).get("completeness") != "partial"
                        or not archive.is_file()):
                    raise DrillError("CLI did not create authenticated partial archive from real dump")
                archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
                key_source = load_key_source(key_file=key_path)
                verified = verify_archive(archive, key_source)
                try:
                    manifest = verified.manifest
                    details = ((manifest.get("components") or {}).get("tdengine") or {}).get("details") or {}
                    if (manifest.get("completeness") != "partial"
                            or (manifest.get("scope") or {}).get("mode") != "drill_subset"
                            or details.get("database") != db):
                        raise DrillError("authenticated manifest is not the expected partial TDengine drill")
                    entries = {e["path"]: e for e in manifest.get("files", []) if e.get("component") == "tdengine"}
                    expected_paths = {f"tdengine/{db}/{rel}" for rel in files}
                    if set(entries) != expected_paths:
                        raise DrillError("authenticated manifest inventory differs from real vendor dump")
                    for rel, blob in files.items():
                        entry = entries[f"tdengine/{db}/{rel}"]
                        if entry.get("size") != len(blob) or entry.get("sha256") != hashlib.sha256(blob).hexdigest():
                            raise DrillError("authenticated manifest size/hash differs from real vendor dump")
                finally:
                    verified.close()
                rc, verified_cli = _cli(["verify", "--archive", str(archive), "--key-file", str(key_path)])
                if (rc != 0 or not verified_cli or verified_cli.get("valid") is not True
                        or verified_cli.get("manifest", {}).get("production_restore_eligible") is not False
                        or verified_cli.get("manifest", {}).get("scope", {}).get("mode") != "drill_subset"
                        or verified_cli.get("manifest", {}).get("components", {}).get("tdengine", {}).get("status") != "BACKED_UP"):
                    raise DrillError("plain authenticated verify did not confirm partial drill manifest")
                rc, _ = _cli(["verify", "--archive", str(archive), "--key-file", str(key_path), "--require-complete"])
                self.assertNotEqual(rc, 0)
                wrong_dest = work / "wrong-key-target"
                rc, _ = _cli([
                    "restore", "--archive", str(archive), "--key-file", str(wrong_key),
                    "--files-target-dir", str(wrong_dest), "--allow-partial-drill", "--tdengine-dump-only",
                ])
                self.assertNotEqual(rc, 0)
                self.assertFalse(wrong_dest.exists())
                phase = "verified-extract"
                extracted = work / "extracted"
                rc, restored = _cli([
                    "restore", "--archive", str(archive), "--key-file", str(key_path),
                    "--files-target-dir", str(extracted), "--allow-partial-drill", "--tdengine-dump-only",
                ])
                if (rc != 0 or not restored or restored.get("engine_restored") is not False
                        or (restored.get("restored", {}).get("tdengine_staging") or {}).get("extracted") is not True):
                    raise DrillError("verified extraction failed or reported an engine restore")
                current: dict[str, bytes] = {}
                expected_extract_paths = {f"tdengine/{db}/{rel}" for rel in files}
                for dirpath, dirnames, filenames in os.walk(extracted):
                    for entry_name in [*dirnames, *filenames]:
                        entry_path = Path(dirpath) / entry_name
                        st_entry = os.lstat(entry_path)
                        if stat.S_ISLNK(st_entry.st_mode):
                            raise DrillError("extracted payload contains a symlink")
                    for fname in filenames:
                        p = Path(dirpath) / fname
                        rel = p.relative_to(extracted).as_posix()
                        if rel not in expected_extract_paths:
                            raise DrillError("extracted payload contains an unexpected file")
                        st = os.lstat(p)
                        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) & 0o077:
                            raise DrillError("extracted payload must be owner-private regular files")
                        current[rel[len(f"tdengine/{db}/"):]] = p.read_bytes()
                if set(current) != set(files) or current != files:
                    raise DrillError("extracted payload bytes differ from original vendor dump")
                shutil.rmtree(dump_root)
                phase = "target-upload"
                src_info = _fresh_owned_container(src_cid, names["src"], run_id)
                dst_info = _fresh_owned_container(dst_cid, names["dst"], run_id)
                _check_network(names["net"], run_id, {src_cid, dst_cid})
                src_mounts = _mount_map(src_info)
                dst_mounts = _mount_map(dst_info)
                if src_mounts != expected_src_mounts or dst_mounts != expected_dst_mounts:
                    raise DrillError("source/target mount identity drifted before restore")
                _assert_restore_target_guard(
                    source_id=src_cid, target_info=dst_info, target_id=dst_cid, run_id=run_id,
                    source_mounts=src_mounts, target_mounts=dst_mounts, target_password=dst_pw,
                    fixture_database=db,
                )
                target_root = f"/tmp/fxrec-restore-{run_id}"
                _docker(["exec", dst_cid, "sh", "-c", 'test ! -e "$1" && mkdir -m 700 "$1"', "sh", target_root], timeout=20)
                payload = _tar_bytes(current, db)
                if len(payload) > MAX_TRANSPORT:
                    raise DrillError("target upload exceeds bound")
                _docker(["exec", "-i", dst_cid, "tar", "--no-same-owner", "-xf", "-", "-C", target_root],
                        data=payload, timeout=45)
                target_db = f"{target_root}/{db}"
                _check_restore_stage_private(dst_cid, [target_root, target_db])
                for rel, blob in current.items():
                    cp = _docker(["exec", dst_cid, "sha256sum", f"{target_db}/{rel}"], timeout=20)
                    fields = cp.stdout.decode("ascii", "strict").strip().split()
                    if fields != [hashlib.sha256(blob).hexdigest(), f"{target_db}/{rel}"]:
                        raise DrillError("uploaded target input checksum mismatch")
                phase = "engine-restore"
                src_info = _fresh_owned_container(src_cid, names["src"], run_id)
                dst_info = _fresh_owned_container(dst_cid, names["dst"], run_id)
                _check_network(names["net"], run_id, {src_cid, dst_cid})
                _assert_restore_target_guard(
                    source_id=src_cid, target_info=dst_info, target_id=dst_cid, run_id=run_id,
                    source_mounts=src_mounts, target_mounts=dst_mounts, target_password=dst_pw,
                    fixture_database=db,
                )
                restore_out = _pty_tool(dst_cid, ["-i", target_root], dst_pw, timeout=120)
                if "SUCCESS (RESTORE)" not in restore_out or "failed=0" not in restore_out:
                    raise DrillError("vendor restore did not report success without failures")
                if "checkpoint disabled" in restore_out.lower():
                    raise DrillError("vendor restore reported checkpoint disabled")
                after = _snapshot(dst_cid, db, dst_pw)
                _check_schema(after, db)
                if after != before:
                    raise DrillError("restored typed engine state differs from seeded source")
                if _snapshot(src_cid, db, src_pw) != before:
                    raise DrillError("source typed state changed during drill")
                if _rows(_sql(dst_cid, f"SELECT COUNT(*) FROM {db}.meters", dst_pw), ["count(*)"]) != [[5]]:
                    raise DrillError("restored target row count is not five")
                phase = "target-guard-post-restore"
                dst_info_now = _fresh_owned_container(dst_cid, names["dst"], run_id)
                with self.assertRaisesRegex(DrillError, "fixture_database_present=true"):
                    _assert_restore_target_guard(
                        source_id=src_cid, target_info=dst_info_now, target_id=dst_cid, run_id=run_id,
                        source_mounts=src_mounts, target_mounts=dst_mounts, target_password=dst_pw,
                        fixture_database=db,
                    )
                phase = "receipt"
                receipt = {
                    "status": "COMPONENT_DRILL_PASS",
                    "run_id": run_id,
                    "source_container_id": src_cid,
                    "target_container_id": dst_cid,
                    "image_manifest_id": image_id,
                    "image_index_id": IMAGE_INDEX_ID,
                    "image_source_tag": IMAGE_SOURCE_TAG,
                    "observed_server_version_source": observed_src_version,
                    "observed_server_version_target": observed_dst_version,
                    "archive_sha256": archive_sha,
                    "archive_partial_only": True,
                    "cli_engine_restored": False,
                    "restored_from_verified_extracted_tree": True,
                    "dump_file_count": len(current),
                    "dump_total_bytes": sum(len(b) for b in current.values()),
                    "dump_inventory_sha256": hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest(),
                    "observed": [
                        "5 typed rows including NULL and duplicate timestamps across two devices",
                        "2 child tables with tags and stable schema preserved",
                        "wrong password rejected", "wrong key and complete verify rejected",
                        "verified extracted bytes matched original dump and authenticated manifest",
                        "source unchanged after fresh target restored",
                        "named volumes distinct including both data and log mounts",
                        "fresh target guard refuses source ID and now-nonempty target",
                    ],
                    "resume_claim": "none; only vendor did not report checkpoint disabled",
                }
                phase = "verified"
        except Exception as exc:
            if isinstance(exc, unittest.SkipTest):
                raise
            detail = str(exc).replace("\n", " ")[:320]
            raise DrillError(f"{type(exc).__name__} during phase={phase}: {detail}") from None
        finally:
            leftovers = _cleanup(created, run_id)
            if leftovers:
                self.fail("task-owned cleanup incomplete: " + ", ".join(sorted(leftovers)) + f" (phase={phase})")
        if receipt is None:
            raise DrillError("drill completed without a receipt")
        receipt["cleanup"] = {"containers": 0, "networks": 0, "volumes": 0}
        print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
