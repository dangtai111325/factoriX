"""Windows-local FactoriX release-owner launcher backend.

The builder/Git archive runs on the shared VPS through fixed ``ssh vps`` argv
vectors.  Private TUF signing keys stay in owner-only NTFS directories on this
Windows machine; only signed public metadata, public roots, hashes, reports and
public artifacts leave the machine.  Nothing here accepts a token, arbitrary
shell command or confirmation bypass.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipfile
from typing import Any, Mapping, Sequence

from . import github_distribution as dist
from . import inventory

TOOL_ROOT = Path(__file__).resolve().parents[2]
ROLES = ("root", "targets", "snapshot", "timestamp")
PUBLISH_ROLES = ("targets", "snapshot", "timestamp")
PROFILES = {"demo": "internal", "staging": "staging"}
DEFAULT_DEMO_KEY_REL = Path("Desktop") / "FactoriX" / "release_key"
STATE_DIR_NAME = "FactoriXRelease"
WORK_DIR_NAME = "FactoriXRelease-work"
STAGING_KEYS_NAME = "staging-keys"
VPS_HOST = "vps"
VPS_REPO = "/srv/dangtai/iiot-platform/repo"
DEFAULT_VPS_OUTPUT_ROOT = "/srv/dangtai/iiot-platform/releases"
REMOTE_PYTHON = "python3"
MAX_METADATA_FILE = 512 * 1024
MAX_SMALL_FILE = 4 * 1024 * 1024
MAX_BUILD_LOG = 8 * 1024 * 1024
MAX_IMAGE_TAR_BYTES = 16 * 1024**3

DEMO_TTL_SECONDS = {
    "targets": 90 * 24 * 60 * 60,
    "snapshot": 60 * 24 * 60 * 60,
    "timestamp": 30 * 24 * 60 * 60,
}


class OwnerError(RuntimeError):
    """A bounded release-owner operation refused or failed."""


@dataclass(frozen=True)
class ReleasePaths:
    profile: str
    channel: str
    key_dir: Path
    repo_root: Path
    work_root: Path
    release_root: Path
    public_roots: Path
    exports: Path
    receipts: Path
    logs: Path
    tmp: Path


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_error(exc: BaseException) -> str:
    return dist.scrub_text(str(exc), 1200)


def _verify_qualified_zip_for_owner(zip_path: Path) -> Any:
    from . import channel as ch, packaging
    return packaging.verify_qualified_zip(zip_path, max_bytes=ch.MAX_ARTIFACT_BYTES)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _sidecar_path(zip_path: Path) -> Path:
    return Path(zip_path).with_suffix(Path(zip_path).suffix + ".sha256")


def _is_reparse(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if os.path.islink(path):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _require_abs_path(value: str | os.PathLike[str], label: str) -> Path:
    raw = Path(value).expanduser()
    if not raw.is_absolute():
        raise OwnerError(f"{label} must be an absolute path")
    return raw


def _is_within(child: Path, parent: Path) -> bool:
    child_res = child.resolve()
    parent_res = parent.resolve()
    return child_res == parent_res or parent_res in child_res.parents


def _env_or_none(name: str) -> str | None:
    value = os.environ.get(name)
    return value if value else None


def resolve_paths(
    profile: str,
    *,
    key_dir: str | os.PathLike[str] | None = None,
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
) -> ReleasePaths:
    if profile not in PROFILES:
        raise OwnerError("Profile must be demo or staging")
    channel = PROFILES[profile]
    state_value = state_root or _env_or_none("FACTORIX_RELEASE_STATE_ROOT")
    if state_value is None:
        local_app_data = _env_or_none("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        state_value = str(Path(local_app_data) / STATE_DIR_NAME)
    repo_root = _require_abs_path(state_value, "Release state root")

    if key_dir is not None:
        key_value: str | os.PathLike[str] = key_dir
    elif profile == "demo":
        key_value = (
            _env_or_none("FACTORIX_RELEASE_KEY_DIR")
            or str(Path.home() / DEFAULT_DEMO_KEY_REL)
        )
    else:
        key_value = _env_or_none("FACTORIX_RELEASE_STAGING_KEY_DIR") or str(repo_root / STAGING_KEYS_NAME)
    resolved_key = _require_abs_path(key_value, "Signing key directory")

    if work_root is not None:
        work_value: str | os.PathLike[str] = work_root
    else:
        work_value = (
            _env_or_none("FACTORIX_RELEASE_WORK_DIR")
            or str(repo_root.parent / WORK_DIR_NAME)
        )
    resolved_work = _require_abs_path(work_value, "Release work directory")
    if _is_within(resolved_work, resolved_key):
        raise OwnerError("Release work/receipts directory must not be inside the signing key directory")
    if _is_within(resolved_work, repo_root):
        raise OwnerError("Release work directory must be outside the TUF repository root")

    return ReleasePaths(
        profile=profile,
        channel=channel,
        key_dir=resolved_key,
        repo_root=repo_root,
        work_root=resolved_work,
        release_root=resolved_work / "releases",
        public_roots=resolved_work / "public-roots",
        exports=resolved_work / "exports",
        receipts=resolved_work / "receipts",
        logs=resolved_work / "logs",
        tmp=resolved_work / "tmp",
    )


def _ensure_local_dir(path: Path, label: str) -> Path:
    if _is_reparse(path):
        raise OwnerError(f"{label} must not be a link or reparse point")
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir() or _is_reparse(path):
        raise OwnerError(f"{label} is not a real directory")
    return path


def _write_atomic(path: Path, data: bytes) -> None:
    _ensure_local_dir(path.parent, "Receipt/state parent")
    temp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with temp.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink(missing_ok=True)


def _write_json_atomic(path: Path, value: Any) -> None:
    _write_atomic(path, (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def _write_receipt(paths: ReleasePaths, name: str, value: Mapping[str, Any]) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.json", name):
        raise OwnerError("Invalid receipt name")
    _ensure_local_dir(paths.receipts, "Receipt directory")
    target = paths.receipts / name
    _write_json_atomic(target, value)
    return target


# --------------------------------------------------------------------------- process / SSH transport
def _exec(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    input_bytes: bytes | None = None,
    timeout: int | None = 3600,
    stdout_path: Path | None = None,
    stderr_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    if not isinstance(argv, (list, tuple)) or not argv:
        raise OwnerError("Internal command vector is invalid")
    parts: list[str] = []
    for item in argv:
        if not isinstance(item, str) or not item or "\x00" in item:
            raise OwnerError("Internal command argument is invalid")
        parts.append(item)
    child_env = os.environ.copy()
    if env:
        child_env.update({str(k): str(v) for k, v in env.items()})
    out_stream = None
    err_stream = None
    out_handle = None
    err_handle = None
    try:
        if stdout_path is not None:
            _ensure_local_dir(stdout_path.parent, "Log directory")
            out_handle = stdout_path.open("wb")
            out_stream = out_handle
        if stderr_path is not None:
            _ensure_local_dir(stderr_path.parent, "Log directory")
            err_handle = stderr_path.open("wb")
            err_stream = err_handle
        try:
            proc = subprocess.run(
                parts,
                cwd=str(cwd) if cwd is not None else None,
                input=input_bytes,
                stdin=None if input_bytes is not None else subprocess.DEVNULL,
                stdout=out_stream if out_stream is not None else subprocess.PIPE,
                stderr=err_stream if err_stream is not None else subprocess.PIPE,
                timeout=timeout,
                shell=False,
                env=child_env,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise OwnerError(f"Command {parts[0]} timed out") from None
        except OSError as exc:
            raise OwnerError(f"Unable to start {parts[0]}: {_safe_error(exc)}") from None
        return {
            "returncode": proc.returncode,
            "stdout": None if out_stream is not None else proc.stdout,
            "stderr": None if err_stream is not None else proc.stderr,
            "stdout_path": str(stdout_path) if stdout_path is not None else None,
            "stderr_path": str(stderr_path) if stderr_path is not None else None,
        }
    finally:
        if out_handle is not None:
            out_handle.close()
        if err_handle is not None:
            err_handle.close()


def _read_bounded(path: Path, max_bytes: int) -> bytes:
    if _is_reparse(path) or not path.is_file():
        raise OwnerError("Expected a regular local file")
    size = path.stat().st_size
    if size <= 0 or size > max_bytes:
        raise OwnerError("Local file is empty or exceeds its size bound")
    return path.read_bytes()


def _read_tail(path: Path, max_bytes: int) -> bytes:
    if not path.exists() or not path.is_file():
        return b""
    size = path.stat().st_size
    with path.open("rb") as stream:
        if size > max_bytes:
            stream.seek(size - max_bytes)
        return stream.read(max_bytes)


def _parse_json_output(text: str | bytes, *, label: str) -> Any:
    if isinstance(text, (bytes, bytearray)):
        try:
            value = bytes(text).decode("utf-8")
        except UnicodeDecodeError:
            raise OwnerError(f"{label} output was not UTF-8") from None
    else:
        value = text
    stripped = value.strip()
    if not stripped:
        raise OwnerError(f"{label} produced no JSON output")
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    decoder = json.JSONDecoder()
    positions = [index for index, char in enumerate(value) if char == "{"]
    for position in reversed(positions):
        try:
            parsed, end = decoder.raw_decode(value[position:])
            if value[position + end :].strip():
                continue
            return parsed
        except json.JSONDecodeError:
            continue
    raise OwnerError(f"{label} output did not contain a valid JSON result")


def _local_tool_env() -> dict[str, str] | None:
    local_app_data = _env_or_none("LOCALAPPDATA")
    if not local_app_data:
        return None
    extra = [
        path
        for path in (
            Path(local_app_data) / "FactoriXRelease" / "tools",
            Path(local_app_data) / "FactoriXRelease" / "gh-cli" / "Program Files" / "GitHub CLI",
        )
        if path.is_dir()
    ]
    if not extra:
        return None
    current = os.environ.get("PATH", "")
    return {"PATH": os.pathsep.join([*(str(path) for path in extra), current])}


def _run_local_cli(args: Sequence[str], *, timeout: int = 3600) -> Any:
    if not isinstance(args, (list, tuple)) or not args:
        raise OwnerError("Local release CLI arguments are empty")
    argv = [sys.executable, "-B", "-m", "tools.release", *[str(a) for a in args]]
    result = _exec(argv, cwd=TOOL_ROOT, timeout=timeout, env=_local_tool_env())
    if result["returncode"] != 0:
        err = dist.scrub_text(result["stderr"] or result["stdout"] or b"")
        raise OwnerError(f"Local release CLI failed: {err or 'exit ' + str(result['returncode'])}")
    return _parse_json_output(result["stdout"] or b"", label="Local release CLI")


def _validate_remote_output_root(remote_root: str | None = None) -> str:
    value = remote_root or _env_or_none("FACTORIX_RELEASE_VPS_OUTPUT_ROOT") or DEFAULT_VPS_OUTPUT_ROOT
    if not isinstance(value, str) or len(value) > 200:
        raise OwnerError("Remote release output root is invalid")
    value = value.rstrip("/")
    if not re.fullmatch(r"/srv/dangtai/iiot-platform/[A-Za-z0-9._/-]+", value) or ".." in value.split("/"):
        raise OwnerError("Remote release output root must be an absolute path under /srv/dangtai/iiot-platform")
    if value == VPS_REPO or value.startswith(VPS_REPO + "/"):
        raise OwnerError("Remote release output root must be outside the Git worktree")
    return value


def _ssh_argv(remote_argv: Sequence[str]) -> list[str]:
    ssh = shutil.which("ssh")
    if not ssh:
        raise OwnerError("OpenSSH client 'ssh' was not found on PATH")
    parts = []
    for item in remote_argv:
        if not isinstance(item, str) or not item or "\x00" in item:
            raise OwnerError("Remote command argument is invalid")
        parts.append(shlex.quote(item))
    remote_command = f"cd {shlex.quote(VPS_REPO)} && " + " ".join(parts)
    return [ssh, "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", VPS_HOST, remote_command]


def _ssh_exec(remote_argv: Sequence[str], *, timeout: int | None = None, stdout_path: Path | None = None, stderr_path: Path | None = None) -> dict[str, Any]:
    return _exec(_ssh_argv(remote_argv), timeout=timeout, stdout_path=stdout_path, stderr_path=stderr_path)


def _remote_python_cli(args: Sequence[str], *, timeout: int | None = None, stdout_path: Path | None = None, stderr_path: Path | None = None) -> dict[str, Any]:
    return _ssh_exec([REMOTE_PYTHON, "-B", "-m", "tools.release", *[str(a) for a in args]], timeout=timeout, stdout_path=stdout_path, stderr_path=stderr_path)


def _validate_remote_path(remote_root: str, relative: Sequence[str]) -> str:
    for part in relative:
        if not isinstance(part, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", part):
            raise OwnerError("Remote artifact path component is invalid")
    path = remote_root.rstrip("/") + "/" + "/".join(relative)
    if not re.fullmatch(r"/srv/dangtai/iiot-platform/[A-Za-z0-9._/-]+", path):
        raise OwnerError("Remote artifact path is invalid")
    return path


def _scp_from_vps(remote_path: str, local_path: Path, *, timeout: int | None = None) -> None:
    if not isinstance(remote_path, str) or not re.fullmatch(r"/srv/dangtai/iiot-platform/[A-Za-z0-9._/-]+", remote_path):
        raise OwnerError("Remote transfer path is invalid")
    scp = shutil.which("scp")
    if not scp:
        raise OwnerError("OpenSSH client 'scp' was not found on PATH")
    _ensure_local_dir(local_path.parent, "Download directory")
    if _is_reparse(local_path):
        raise OwnerError("Download destination must not be a link or reparse point")
    argv = [scp, "-q", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", f"{VPS_HOST}:{remote_path}", str(local_path)]
    result = _exec(argv, timeout=timeout)
    if result["returncode"] != 0:
        err = dist.scrub_text(result["stderr"] or result["stdout"] or b"")
        raise OwnerError(f"Evidence/package transfer failed: {err or 'exit ' + str(result['returncode'])}")


def _download_remote_file(
    remote_path: str,
    local_path: Path,
    *,
    expected_sha256: str | None = None,
    max_bytes: int | None = None,
    timeout: int | None = None,
) -> Path:
    if local_path.exists():
        if _is_reparse(local_path) or not local_path.is_file():
            raise OwnerError("Existing local evidence path is unsafe")
        if expected_sha256 is not None and _sha256_file(local_path) != expected_sha256:
            raise OwnerError("Existing local evidence differs from remote evidence; refusing to overwrite")
        if max_bytes is not None and local_path.stat().st_size > max_bytes:
            raise OwnerError("Existing local evidence exceeds its size bound")
        return local_path
    temp = local_path.with_name(f".{local_path.name}.{secrets.token_hex(6)}.part")
    try:
        _scp_from_vps(remote_path, temp, timeout=timeout)
        if temp.stat().st_size <= 0 or (max_bytes is not None and temp.stat().st_size > max_bytes):
            raise OwnerError("Transferred evidence is empty or exceeds its size bound")
        if expected_sha256 is not None and _sha256_file(temp) != expected_sha256:
            raise OwnerError("Transferred evidence SHA-256 did not match remote evidence")
        os.replace(temp, local_path)
        return local_path
    finally:
        if temp.exists():
            temp.unlink(missing_ok=True)


def _remote_release_index(remote_root: str) -> dict[str, Any]:
    result = _remote_python_cli(["--output-root", remote_root, "list"], timeout=120)
    if result["returncode"] != 0:
        err = dist.scrub_text(result["stderr"] or result["stdout"] or b"")
        raise OwnerError(f"VPS release index could not be read: {err or 'exit ' + str(result['returncode'])}")
    value = _parse_json_output(result["stdout"] or b"", label="VPS release index")
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("releases"), dict):
        raise OwnerError("VPS release index has an unexpected schema")
    return value


def _remote_head_sha() -> str:
    result = _ssh_exec(["git", "-C", VPS_REPO, "rev-parse", "HEAD"], timeout=120)
    if result["returncode"] != 0:
        err = dist.scrub_text(result["stderr"] or result["stdout"] or b"")
        raise OwnerError(f"Could not resolve VPS HEAD: {err}")
    sha = (result["stdout"] or b"").decode("ascii", errors="replace").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise OwnerError("VPS HEAD did not resolve to a full commit SHA")
    return sha


# --------------------------------------------------------------------------- channel metadata helpers
def _read_channel_file(paths: ReleasePaths, filename: str, *, max_bytes: int = MAX_METADATA_FILE) -> bytes | None:
    base = paths.repo_root / paths.channel / "metadata"
    path = base / filename
    if _is_reparse(base) or _is_reparse(path):
        raise OwnerError("Channel metadata path must not contain links or reparse points")
    if not path.exists():
        return None
    if not path.is_file():
        raise OwnerError("Channel metadata path is not a regular file")
    if sys.platform == "win32" and os.name == "nt":
        from . import windows_key_acl

        try:
            return windows_key_acl.read_owner_only_key(path, max_bytes)
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise OwnerError(_safe_error(exc)) from None
    size = path.stat().st_size
    if size <= 0 or size > max_bytes:
        raise OwnerError("Channel metadata file is empty or exceeds its size bound")
    return path.read_bytes()


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _load_json_metadata(raw: bytes, label: str) -> dict[str, Any]:
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise OwnerError(f"{label} metadata is not valid JSON") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("signed"), dict):
        raise OwnerError(f"{label} metadata is malformed")
    return doc


def _root_info(paths: ReleasePaths) -> dict[str, Any]:
    raw = _read_channel_file(paths, "root.json")
    if raw is None:
        raise OwnerError("Signing channel is not initialized (root.json is missing)")
    doc = _load_json_metadata(raw, "Root")
    signed = doc["signed"]
    roles = signed.get("roles")
    if not isinstance(roles, dict):
        raise OwnerError("Root metadata roles are missing")
    role_keyids: dict[str, list[str]] = {}
    for role in ROLES:
        role_obj = roles.get(role)
        if not isinstance(role_obj, dict) or not isinstance(role_obj.get("keyids"), list) or not role_obj["keyids"]:
            raise OwnerError(f"Root metadata role {role!r} is missing key IDs")
        if not all(isinstance(item, str) for item in role_obj["keyids"]):
            raise OwnerError("Root metadata key IDs are invalid")
        role_keyids[role] = list(role_obj["keyids"])
    return {
        "bytes": raw,
        "sha256": _sha256_bytes(raw),
        "version": signed.get("version"),
        "expires": signed.get("expires"),
        "role_keyids": role_keyids,
        "root_keyids": role_keyids["root"],
    }


def _metadata_state(paths: ReleasePaths) -> dict[str, Any]:
    root_doc = _load_json_metadata(_read_channel_file(paths, "root.json") or b"", "Root")
    timestamp_raw = _read_channel_file(paths, "timestamp.json")
    if timestamp_raw is None:
        raise OwnerError("Channel timestamp.json is missing")
    timestamp_doc = _load_json_metadata(timestamp_raw, "Timestamp")
    snapshot_version = None
    snapshot_meta = timestamp_doc["signed"].get("meta", {}).get("snapshot.json")
    if isinstance(snapshot_meta, dict):
        snapshot_version = snapshot_meta.get("version")
    snapshot_doc = None
    targets_version = None
    if isinstance(snapshot_version, int) and snapshot_version >= 1:
        snapshot_raw = _read_channel_file(paths, f"{snapshot_version}.snapshot.json")
        if snapshot_raw is not None:
            snapshot_doc = _load_json_metadata(snapshot_raw, "Snapshot")
            targets_meta = snapshot_doc["signed"].get("meta", {}).get("targets.json")
            if isinstance(targets_meta, dict):
                targets_version = targets_meta.get("version")
    targets_doc = None
    if isinstance(targets_version, int) and targets_version >= 1:
        targets_raw = _read_channel_file(paths, f"{targets_version}.targets.json")
        if targets_raw is not None:
            targets_doc = _load_json_metadata(targets_raw, "Targets")
    return {
        "root_doc": root_doc,
        "timestamp_doc": timestamp_doc,
        "snapshot_doc": snapshot_doc,
        "targets_doc": targets_doc,
        "versions": {
            "root": root_doc["signed"].get("version"),
            "targets": targets_version,
            "snapshot": snapshot_version,
            "timestamp": timestamp_doc["signed"].get("version"),
        },
        "expiries": {
            "root": root_doc["signed"].get("expires"),
            "targets": targets_doc["signed"].get("expires") if targets_doc else None,
            "snapshot": snapshot_doc["signed"].get("expires") if snapshot_doc else None,
            "timestamp": timestamp_doc["signed"].get("expires"),
        },
    }


def _key_dir_entries(key_dir: Path) -> dict[str, bool]:
    if _is_reparse(key_dir):
        raise OwnerError("Signing key directory must not be a link or reparse point")
    if not key_dir.exists() or not key_dir.is_dir():
        raise OwnerError("Signing key directory does not exist; prepare the protected owner-only NTFS directory first")
    names = {entry.name for entry in key_dir.iterdir()}
    allowed = {f"{role}.pem" for role in ROLES}
    unexpected = sorted(names - allowed)
    if unexpected:
        raise OwnerError(f"Signing key directory contains unexpected entries: {', '.join(unexpected)}")
    present: dict[str, bool] = {}
    for role in ROLES:
        path = key_dir / f"{role}.pem"
        if path.exists():
            if _is_reparse(path) or not path.is_file():
                raise OwnerError(f"Signing key file for role {role} is not a regular file")
            present[role] = True
        else:
            present[role] = False
    return present


def _load_signer_key_id(key_dir: Path, role: str) -> str:
    from . import channel as ch

    path = key_dir / f"{role}.pem"
    try:
        signer = ch.load_signer(path)
    except Exception as exc:
        raise OwnerError(f"Signing key for role {role} could not be loaded safely: {_safe_error(exc)}") from None
    key_id = getattr(getattr(signer, "public_key", None), "keyid", None)
    if not isinstance(key_id, str) or not key_id:
        raise OwnerError(f"Signing key for role {role} did not expose a public key ID")
    return key_id


def _verify_initial_metadata(paths: ReleasePaths, expected_key_ids: Mapping[str, str]) -> dict[str, Any]:
    from . import channel as ch

    root_raw = _read_channel_file(paths, "root.json")
    if root_raw is None:
        raise OwnerError("Channel is not initialized")
    try:
        root_md = ch.Metadata.from_bytes(root_raw)
        if not isinstance(root_md.signed, ch.Root):
            raise OwnerError("Channel root metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Root.type, root_md.signed_bytes, root_md.signatures)
    except OwnerError:
        raise
    except Exception as exc:
        raise OwnerError(f"Channel root metadata did not verify: {_safe_error(exc)}") from None
    for role in ROLES:
        role_obj = root_md.signed.roles.get(role)
        if role_obj is None or list(role_obj.keyids) != [expected_key_ids[role]]:
            raise OwnerError(
                f"Existing trusted {role} key does not match this signing key directory; refusing to replace a trusted key"
            )
    timestamp_raw = _read_channel_file(paths, "timestamp.json")
    if timestamp_raw is None:
        raise OwnerError("Channel timestamp metadata is missing")
    try:
        timestamp_md = ch.Metadata.from_bytes(timestamp_raw)
        if not isinstance(timestamp_md.signed, ch.Timestamp):
            raise OwnerError("Channel timestamp metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Timestamp.type, timestamp_md.signed_bytes, timestamp_md.signatures)
        snapshot_version = timestamp_md.signed.snapshot_meta.version
        snapshot_raw = _read_channel_file(paths, f"{snapshot_version}.snapshot.json")
        if snapshot_raw is None:
            raise OwnerError("Channel snapshot metadata is missing")
        snapshot_md = ch.Metadata.from_bytes(snapshot_raw)
        if not isinstance(snapshot_md.signed, ch.Snapshot):
            raise OwnerError("Channel snapshot metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Snapshot.type, snapshot_md.signed_bytes, snapshot_md.signatures)
        timestamp_md.signed.snapshot_meta.verify_length_and_hashes(snapshot_raw)
        targets_meta = snapshot_md.signed.meta.get("targets.json")
        if targets_meta is None:
            raise OwnerError("Channel snapshot does not reference targets.json")
        targets_raw = _read_channel_file(paths, f"{targets_meta.version}.targets.json")
        if targets_raw is None:
            raise OwnerError("Channel targets metadata is missing")
        targets_md = ch.Metadata.from_bytes(targets_raw)
        if not isinstance(targets_md.signed, ch.Targets):
            raise OwnerError("Channel targets metadata has the wrong type")
        root_md.signed.verify_delegate(ch.Targets.type, targets_md.signed_bytes, targets_md.signatures)
        targets_meta.verify_length_and_hashes(targets_raw)
    except OwnerError:
        raise
    except Exception as exc:
        raise OwnerError(f"Channel metadata chain did not verify: {_safe_error(exc)}") from None
    return _root_info(paths)


def _ensure_public_root_copy(paths: ReleasePaths, root_bytes: bytes) -> Path:
    _ensure_local_dir(paths.public_roots, "Public root directory")
    target = paths.public_roots / f"{paths.profile}-root.json"
    if target.exists():
        if _is_reparse(target) or not target.is_file():
            raise OwnerError("Public root copy is unsafe")
        current = target.read_bytes()
        if current != root_bytes:
            raise OwnerError("Public root copy differs from the channel root; root rotation is not automated")
        return target
    _write_atomic(target, root_bytes)
    if _sha256_file(target) != _sha256_bytes(root_bytes):
        raise OwnerError("Public root copy did not verify after writing")
    return target


def _check_profile_separation(paths: ReleasePaths, role_keyids: Mapping[str, Sequence[str]]) -> None:
    other_profile = "staging" if paths.profile == "demo" else "demo"
    other_channel = PROFILES[other_profile]
    other_root = paths.repo_root / other_channel / "metadata" / "root.json"
    if not other_root.exists():
        return
    from . import channel as ch

    try:
        raw = _read_channel_file(ReleasePaths(
            profile=other_profile,
            channel=other_channel,
            key_dir=paths.key_dir,
            repo_root=paths.repo_root,
            work_root=paths.work_root,
            release_root=paths.release_root,
            public_roots=paths.public_roots,
            exports=paths.exports,
            receipts=paths.receipts,
            logs=paths.logs,
            tmp=paths.tmp,
        ), "root.json")
        if raw is None:
            return
        doc = ch.Metadata.from_bytes(raw)
        if not isinstance(doc.signed, ch.Root):
            return
        other_ids = {kid for role in ROLES for kid in doc.signed.roles[role].keyids}
    except Exception:
        return
    current_ids = {kid for role in ROLES for kid in role_keyids[role]}
    if current_ids & other_ids:
        raise OwnerError("Staging and demo signing key sets must be completely separate")


def _assert_distribution_config() -> None:
    from . import channel as ch

    if ch.REMOTE_REPOSITORY_BY_CHANNEL != dist.PACKAGE_BY_CHANNEL:
        raise OwnerError("Release channel registry mapping diverges from the fixed distribution configuration")


# --------------------------------------------------------------------------- init
def init_signing(
    profile: str = "demo",
    *,
    key_dir: str | os.PathLike[str] | None = None,
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    paths = resolve_paths(profile, key_dir=key_dir, state_root=state_root, work_root=work_root)
    _assert_distribution_config()
    present = _key_dir_entries(paths.key_dir)
    if not paths.repo_root.exists() or not paths.repo_root.is_dir() or _is_reparse(paths.repo_root):
        raise OwnerError("TUF repository root does not exist or is unsafe; prepare the protected owner-only root first")

    channel_dir = paths.repo_root / paths.channel
    metadata_dir = channel_dir / "metadata"
    root_file = metadata_dir / "root.json"
    initialized = root_file.exists()
    general_entries = sorted(entry.name for entry in paths.repo_root.iterdir())
    allowed_root_entries = {"internal", "staging", STAGING_KEYS_NAME, "test-keys"}
    unexpected_root = [
        name for name in general_entries
        if name not in allowed_root_entries and name not in (paths.channel,)
    ]
    if not initialized and unexpected_root:
        raise OwnerError(
            "TUF repository root must be empty before first initialization (unexpected: "
            + ", ".join(unexpected_root[:5])
            + ")"
        )
    if initialized:
        missing_roles = [role for role in ROLES if not present[role]]
        if missing_roles:
            raise OwnerError(
                "Trusted signing key is missing for role(s): "
                + ", ".join(missing_roles)
                + "; restore the offline backup instead of generating a replacement"
            )
        key_ids = {role: _load_signer_key_id(paths.key_dir, role) for role in ROLES}
        root_info = _verify_initial_metadata(paths, key_ids)
        role_results = [{"role": role, "status": "existing", "key_id": key_ids[role]} for role in ROLES]
        status = "reused"
    else:
        if channel_dir.exists() and not _is_reparse(channel_dir):
            raise OwnerError("Channel directory exists without initialized metadata; refusing to overwrite partial state")
        key_ids: dict[str, str] = {}
        role_results: list[dict[str, Any]] = []
        for role in ROLES:
            if present[role]:
                key_ids[role] = _load_signer_key_id(paths.key_dir, role)
                role_results.append({"role": role, "status": "existing", "key_id": key_ids[role]})
            else:
                result = _run_local_cli(
                    [
                        "channel",
                        "keygen",
                        "--role",
                        role,
                        "--key-dir",
                        str(paths.key_dir),
                        "--apply",
                    ],
                    timeout=300,
                )
                key_id = result.get("key_id") if isinstance(result, dict) else None
                if (
                    not isinstance(result, dict)
                    or result.get("status") != "generated"
                    or result.get("role") != role
                    or result.get("filename") != f"{role}.pem"
                    or not isinstance(key_id, str)
                    or not key_id
                ):
                    raise OwnerError(f"Key generation result for role {role} was not the expected public summary")
                key_ids[role] = _load_signer_key_id(paths.key_dir, role)
                if key_ids[role] != key_id:
                    raise OwnerError(f"Generated signing key for role {role} did not match the CLI public key ID")
                role_results.append({"role": role, "status": "generated", "key_id": key_ids[role]})
        init_args = [
            "channel",
            "init",
            "--repository",
            str(paths.repo_root),
            "--channel",
            paths.channel,
            "--root-key",
            str(paths.key_dir / "root.pem"),
            "--targets-key",
            str(paths.key_dir / "targets.pem"),
            "--snapshot-key",
            str(paths.key_dir / "snapshot.pem"),
            "--timestamp-key",
            str(paths.key_dir / "timestamp.pem"),
            "--apply",
        ]
        _check_profile_separation(paths, {role: [key_ids[role]] for role in ROLES})
        try:
            result = _run_local_cli(init_args, timeout=600)
            if (
                not isinstance(result, dict)
                or result.get("status") != "initialized"
                or result.get("channel") != paths.channel
            ):
                raise OwnerError("Channel initialization result was not the expected initialized summary")
            if result.get("role_keyids") != {role: [key_ids[role]] for role in ROLES}:
                raise OwnerError("Channel initialization key IDs did not match the local signing keys")
        except OwnerError:
            if not root_file.exists():
                raise
            # A concurrent/previous initialization won the exclusive channel publish; verify it below.
        root_info = _verify_initial_metadata(paths, key_ids)
        status = "initialized"

    _check_profile_separation(paths, root_info["role_keyids"])
    public_root = _ensure_public_root_copy(paths, root_info["bytes"])
    state = _metadata_state(paths)
    distribution = dist.preflight_distribution()
    output = {
        "action": "initialize-release-signing",
        "profile": paths.profile,
        "channel": paths.channel,
        "status": status,
        "key_dir": str(paths.key_dir),
        "repository": str(paths.repo_root),
        "roles": role_results,
        "metadata_versions": state["versions"],
        "expiries": state["expiries"],
        "public_root": {
            "path": str(public_root),
            "sha256": root_info["sha256"],
            "root_keyids": root_info["root_keyids"],
            "role_keyids": root_info["role_keyids"],
            "version": root_info["version"],
            "expires": root_info["expires"],
        },
        "distribution": distribution,
        "private_key_exported": False,
        "generated_at": utc_now_iso(),
    }
    _write_receipt(paths, "init-signing.json", output)
    return output


# --------------------------------------------------------------------------- release evidence transfer
def _sync_release_mirror(remote_root: str, version: str, paths: ReleasePaths) -> dict[str, Any]:
    remote_index = _remote_release_index(remote_root)
    entry = remote_index["releases"].get(version)
    if not isinstance(entry, dict):
        raise OwnerError(f"Release {version} is not present in the VPS release index")
    if entry.get("state") != "qualified":
        raise OwnerError(f"Release {version} on VPS is not qualified (state={entry.get('state')!r})")
    sha256 = entry.get("sha256")
    source_commit = entry.get("source_commit")
    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise OwnerError("VPS release index SHA-256 is invalid")
    if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise OwnerError("VPS release index source commit is invalid")
    build_id = entry.get("build_id")
    mirror_root = paths.release_root
    if build_id is not None:
        build_id = inventory.build_id_key(build_id)
        for directory in (mirror_root, mirror_root / "rebuilds", mirror_root / "rebuilds" / build_id,
                          mirror_root / "rebuilds" / build_id / "qualified"):
            _ensure_local_dir(directory, "Local rebuild directory")
        mirror_root = mirror_root / "rebuilds" / build_id
    qualified = mirror_root / "qualified" / version
    _ensure_local_dir(qualified, "Local qualified release directory")
    zip_name = f"FactoriX-{version}-linux-amd64-online.zip"
    relative_base = ["qualified", version]
    downloads: list[str] = []

    def fetch(name: str, *, max_bytes: int, expected_sha: str | None = None) -> Path:
        local = qualified / name
        remote = _validate_remote_path(remote_root, [*relative_base, name])
        existed = local.exists()
        resolved = _download_remote_file(remote, local, expected_sha256=expected_sha, max_bytes=max_bytes)
        if not existed:
            downloads.append(name)
        return resolved

    local_zip = fetch(zip_name, max_bytes=32 * 1024**3, expected_sha=sha256)
    sidecar = fetch(zip_name + ".sha256", max_bytes=4096)
    sidecar_text = sidecar.read_text(encoding="ascii")
    match = re.fullmatch(r"([0-9a-f]{64}) [ *]([^\r\n]+)\r?\n?", sidecar_text)
    if not match or match.group(1) != sha256 or match.group(2) != zip_name:
        raise OwnerError("Qualified ZIP checksum sidecar does not match the VPS release index")
    report_json = fetch("acceptance-report.json", max_bytes=MAX_SMALL_FILE)
    report_md = fetch("acceptance-report.md", max_bytes=MAX_SMALL_FILE)
    try:
        report = json.loads(report_json.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise OwnerError("Qualified acceptance report JSON is malformed") from None
    if not isinstance(report, dict):
        raise OwnerError("Qualified acceptance report JSON has an unexpected shape")
    if report_md.stat().st_size <= 0:
        raise OwnerError("Qualified acceptance report Markdown is empty")

    if build_id is not None and report.get("build_id") != build_id:
        raise OwnerError("Acceptance report build identity does not match the VPS index")
    local_index_path = mirror_root / "release-index.json"
    if local_index_path.exists():
        local_index = inventory.read_index(mirror_root)
    else:
        local_index = {"schema_version": 1, "releases": {}}
    for remote_version, remote_entry in remote_index["releases"].items():
        inventory.version_key(remote_version)
        if not isinstance(remote_entry, dict):
            raise OwnerError("VPS release index contains a malformed entry")
        if (build_id is not None and remote_version != version) or (build_id is None and remote_entry.get("build_id") is not None):
            continue  # rebuilt media lives in a separate, build-specific mirror
        merged = dict(remote_entry)
        previous = local_index["releases"].get(remote_version)
        if isinstance(previous, dict):
            for key in ("distributed", "active_channels", "channel_sequences"):
                if key not in merged and key in previous:
                    merged[key] = previous[key]
        local_index["releases"][remote_version] = merged
    _write_json_atomic(local_index_path, local_index)

    local_entry = local_index["releases"].get(version)
    return {
        "entry": local_entry,
        "source_commit": source_commit,
        "sha256": sha256,
        "zip_path": local_zip,
        "sidecar_path": sidecar,
        "report_json_path": report_json,
        "report_md_path": report_md,
        "report": report,
        "downloads": downloads,
        "remote_output_root": remote_root,
    }


def _export_installer_aliases(source: Path, verified: Any, destination: Path) -> dict[str, str]:
    """Publish two independently copyable names for the same verified universal media."""
    for parent in (destination, *destination.parents):
        if _is_reparse(parent):
            raise OwnerError("Installer export path contains a link or reparse point")
    _ensure_local_dir(destination, "Installer export directory")
    version = verified.manifest["version"]
    commit = verified.manifest["source_commit"]
    sha = verified.zip_sha256
    stem = f"FactoriX-IIoT-Platform-{version}"
    names = {target: f"{stem}-{target}-x64.zip" for target in ("windows", "linux")}
    launchers = {"windows": "Setup-Windows.exe", "linux": "bash setup-linux.sh"}
    metadata = {
        "version": version, "source_commit": commit,
        "alembic_head": verified.manifest["alembic_head"],
        "manifest_sha256": verified.manifest_sha256,
        "ota": verified.manifest.get("capabilities", {}).get("ota") is True,
        "artifacts": {target: {"file": name, "sha256": sha, "bytes": verified.zip_length,
                               "launcher": launchers[target]} for target, name in names.items()},
    }
    updates = (
        "Open Administration → Software Updates to check for signed application updates. "
        "Before repeated upgrades, [refresh older host Agents](https://github.com/dangtai111325/factoriX/blob/iiot-platform/wiki/README.md#agent-maintenance) from the matching signed installer. Only compatible releases with the same database schema can be applied. Check each installation separately. Choose Check for updates, review the target, then choose Install update and Confirm downtime and install. Data collection may pause briefly. After reconnecting, reload the console and verify the installed version."
        if metadata["ota"] else "This installer does not enable software updates."
    )
    readme = f"""# FactoriX IIoT Platform {version} — Demo Preview

Source commit: `{commit}`. Both ZIP names contain the same verified cross-platform payload.
Compare SHA-256 with the adjacent `.zip.sha256` before extracting. This demo is not commercial-qualified.

1. Prepare x64 Linux with Docker Engine and Compose v2, or x64 Windows with Docker Desktop
   running Linux containers. During application startup, check Docker Desktop for file sharing
   requests. Approve only paths under the current installation. Docker may ask separately for
   update-control, update-secret and each of the five runtime-secrets files. Do not share the
   entire user profile. If setup times out, review the installation status before retrying.
2. Extract the entire ZIP. Run `Setup-Windows.exe` on Windows or `bash setup-linux.sh` on Linux.
   Review prerequisites and third-party notices, choose the settings and click Install.
   The installer pulls pinned dependencies from official registries and provisions all four services.
3. In Setup or FactoriX Manager, select that installation and choose **Continue setup**.
   Create your administrator over local-only HTTP or verified HTTPS. Save the password privately.
4. On failure, open the log location shown in Setup or Manager and use Retry after fixing the reported issue.

{updates}

Install into a new managed location. Repair and Resume require the exact original media.
Do not reuse the ZIP for an existing installation just because the version number matches.
"""
    files: dict[str, bytes | None] = {name: None for name in names.values()}
    files.update({name + ".sha256": f"{sha}  {name}\n".encode("ascii") for name in names.values()})
    files[stem + "-install.md"] = readme.encode("utf-8")
    files[stem + "-build.json"] = (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode("utf-8")
    pending = {}
    linked = []
    with tempfile.TemporaryDirectory(prefix=".factorix-export-", dir=destination) as staging:
        try:
            for name, data in files.items():
                final = destination / name
                if os.path.lexists(final):
                    expected_size = verified.zip_length if data is None else len(data)
                    if (_is_reparse(final) or not final.is_file() or final.stat().st_size != expected_size
                            or (_sha256_file(final) != sha if data is None else final.read_bytes() != data)):
                        raise OwnerError(f"Installer export conflicts with an existing file: {name}")
                    continue
                temp = Path(staging) / name
                with temp.open("xb") as stream:
                    if data is None:
                        with source.open("rb") as original:
                            shutil.copyfileobj(original, stream, 4 * 1024 * 1024)
                    else:
                        stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if data is None and (temp.stat().st_size != verified.zip_length or _sha256_file(temp) != sha):
                    raise OwnerError(f"Copied installer SHA-256 does not match: {name}")
                pending[final] = temp
            for final, temp in pending.items():
                # Same filesystem, atomic and never clobbers an existing path.
                os.link(temp, final)
                linked.append((final, temp))
        except Exception:
            for final, temp in reversed(linked):
                if not _is_reparse(final) and final.is_file() and final.samefile(temp):
                    final.unlink()
            raise
    return {"windows": str(destination / names["windows"]), "linux": str(destination / names["linux"]),
            "readme": str(destination / (stem + "-install.md")),
            "build_info": str(destination / (stem + "-build.json"))}


def build_installer(
    version: str,
    *,
    ref: str = "HEAD",
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
    remote_root: str | None = None,
    export_dir: str | os.PathLike[str] | None = None,
    rebuild_from_sha256: str | None = None,
) -> dict[str, Any]:
    from . import packaging

    version = inventory.version_key(version)
    if not isinstance(ref, str) or (ref != "HEAD" and not re.fullmatch(r"[0-9a-f]{40}", ref)):
        raise OwnerError("Build reference must be HEAD or a full 40-character lowercase commit SHA")
    commit = _remote_head_sha() if ref == "HEAD" else ref
    export = _require_abs_path(
        export_dir or Path.home() / "Desktop" / "FactoriX" / "releases", "Installer export directory"
    )
    paths = resolve_paths("staging", state_root=state_root, work_root=work_root)
    output_root = _validate_remote_output_root(remote_root)
    _ensure_local_dir(paths.receipts, "Receipt directory")
    _ensure_local_dir(paths.logs, "Log directory")
    name = f"FactoriX-{version}-linux-amd64-online.zip"

    remote_index = _remote_release_index(output_root)
    existing = remote_index["releases"].get(version)
    status = "built"
    log_stdout = log_stderr = None
    expected_new = None
    if rebuild_from_sha256 is not None:
        inventory.sha256_key(rebuild_from_sha256)
        if export_dir is None:
            raise OwnerError("Specify a separate --export-dir for rebuilt media")
        if not isinstance(existing, dict) or existing.get("state") != "qualified" or existing.get("sha256") != rebuild_from_sha256:
            raise OwnerError("Rebuild requires the current qualified VPS ZIP SHA-256")
    if isinstance(existing, dict) and rebuild_from_sha256 is None:
        if existing.get("state") != "qualified":
            raise OwnerError(f"Release {version} already exists on VPS with state {existing.get('state')!r}; refusing to overwrite")
        if existing.get("source_commit") != commit:
            raise OwnerError(f"Release {version} already exists from a different commit SHA")
        status = "transferred_existing"
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        log_stdout = paths.logs / f"build-{version}-{stamp}.stdout.log"
        log_stderr = paths.logs / f"build-{version}-{stamp}.stderr.log"
        remote_args = [
            "build",
            "--ref",
            commit,
            "--version",
            version,
            "--platform",
            "linux/amd64",
            "--package",
            "online",
            "--output-root",
            output_root,
        ]
        if rebuild_from_sha256 is not None:
            remote_args.extend(("--rebuild-from-sha256", rebuild_from_sha256))
        result = _remote_python_cli(remote_args, timeout=None, stdout_path=log_stdout, stderr_path=log_stderr)
        if result["returncode"] != 0:
            tail = dist.scrub_text(_read_tail(log_stderr, 4000) or _read_tail(log_stdout, 4000))
            raise OwnerError(
                f"VPS installer build failed (exit {result['returncode']}): {tail}. Logs: {log_stdout}, {log_stderr}"
            )
        parsed = _parse_json_output(_read_tail(log_stdout, MAX_BUILD_LOG), label="VPS build")
        if not isinstance(parsed, dict) or parsed.get("state") != "qualified":
            raise OwnerError("VPS build did not return a qualified candidate")
        sha = parsed.get("sha256")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise OwnerError("VPS build result has an invalid ZIP SHA-256")
        expected_remote_zip = _validate_remote_path(output_root, ["qualified", version, name])
        if parsed.get("zip") != expected_remote_zip:
            raise OwnerError("VPS build result did not point at the expected qualified ZIP path")
        if rebuild_from_sha256 is not None:
            expected_new = (inventory.build_id_key(parsed.get("build_id")), sha)
            if sha == rebuild_from_sha256:
                raise OwnerError("Rebuilt ZIP unexpectedly matches the prior release")

    try:
        mirror = _sync_release_mirror(output_root, version, paths)
        entry = mirror["entry"]
        if expected_new is not None and (entry.get("build_id"), entry.get("sha256")) != expected_new:
            raise OwnerError("Qualified rebuild changed before retrieval")
        verified = packaging.verify_qualified_zip(mirror["zip_path"], max_bytes=32 * 1024**3)
        report = mirror["report"]
        if (mirror["source_commit"] != commit or verified.manifest.get("source_commit") != commit
                or verified.manifest.get("version") != version or verified.zip_sha256 != mirror["sha256"]
                or report.get("status") != "PASS" or report.get("source_commit") != commit
                or report.get("version") != version or report.get("sha256") != verified.zip_sha256
                or report.get("zip_bytes") != verified.zip_length
                or entry.get("platform_qualification", {}).get("linux") != "PASS"):
            raise OwnerError("Qualified installer/report does not match the requested revision and ZIP identity")
        exported = _export_installer_aliases(mirror["zip_path"], verified, export)
    except (ValueError, RuntimeError, OSError) as exc:
        error = _safe_error(exc)
        failure = paths.logs / f"build-{version}-{secrets.token_hex(6)}.transfer-error.json"
        _write_json_atomic(failure, {
            "version": version, "source_commit": commit, "at": utc_now_iso(), "error": error,
            "remote_build_stdout": str(log_stdout) if log_stdout else None,
            "remote_build_stderr": str(log_stderr) if log_stderr else None,
        })
        raise OwnerError(f"Installer transfer/export failed: {error}. Log: {failure}") from None
    remote_zip = _validate_remote_path(output_root, ["qualified", version, name])
    receipt = {
        "action": "build-installer",
        "status": status,
        "version": version,
        "requested_ref": ref,
        "resolved_ref": commit,
        "exports": exported,
        "source_commit": entry.get("source_commit"),
        "zip_sha256": entry.get("sha256"),
        "qualification": entry.get("platform_qualification"),
        "remote_output_root": output_root,
        "remote_zip": remote_zip,
        "local_zip": str(mirror["zip_path"]),
        "local_sidecar": str(mirror["sidecar_path"]),
        "local_report_json": str(mirror["report_json_path"]),
        "local_report_md": str(mirror["report_md_path"]),
        "downloaded": mirror["downloads"],
        "report_status": mirror["report"].get("status"),
        "log_stdout": str(log_stdout) if log_stdout else None,
        "log_stderr": str(log_stderr) if log_stderr else None,
        "transferred_at": utc_now_iso(),
    }
    build_id = entry.get("build_id")
    if build_id is not None:
        receipt.update(build_id=inventory.build_id_key(build_id), supersedes_sha256=inventory.sha256_key(entry.get("supersedes_sha256")))
    receipt_path = _write_receipt(paths, f"build-reissue-{build_id}.json" if build_id else f"build-{version}.json", receipt)
    return {**receipt, "receipt": str(receipt_path)}


# --------------------------------------------------------------------------- publish / candidate
def _approval_binding(release: Any, root_info: Mapping[str, Any], channel: str) -> dict[str, Any]:
    package = dist.PACKAGE_BY_CHANNEL[channel]
    return {
        "version": release.version,
        "source_commit": release.source_commit,
        "artifact": {
            "name": release.artifact_name,
            "length": release.length,
            "sha256": release.sha256,
        },
        "oci": {
            "reference": release.oci_reference,
            "manifest_digest": release.oci_manifest_digest,
            "config_identity": release.oci_config_identity,
        },
        "public_root_sha256": root_info["sha256"],
        "public_root_keyids": list(root_info["root_keyids"]),
        "distribution_repository": dist.DISTRIBUTION_REPOSITORY,
        "branch": dist.DISTRIBUTION_BRANCH,
        "channel": channel,
        "package": package,
        "visibility": "public" if channel == dist.PUBLIC_CHANNEL else "private",
    }


def _approval_phrase(channel: str, version: str, binding: Mapping[str, Any]) -> str:
    canonical = json.dumps(binding, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    return f"PUBLISH {channel.upper()} {version} {digest}"


def _prompt_confirmation(phrase: str, binding: Mapping[str, Any]) -> None:
    print("FactoriX publish candidate (no remote operation performed yet):", file=sys.stderr)
    print(json.dumps(binding, ensure_ascii=False, indent=2, sort_keys=True), file=sys.stderr)
    print(f"To approve this exact candidate, type:\n{phrase}", file=sys.stderr)
    try:
        typed = input()
    except (EOFError, OSError):
        typed = ""
    if not isinstance(typed, str) or typed.strip() != phrase:
        raise OwnerError("Publish cancelled: exact owner confirmation was not provided; no remote operation was performed")


def _extract_zip_text(zip_path: Path, member: str, *, max_bytes: int = 512 * 1024) -> str:
    try:
        with zipfile.ZipFile(zip_path) as archive:
            try:
                info = archive.getinfo(member)
            except KeyError:
                raise OwnerError(f"Qualified ZIP is missing required member {member}") from None
            if info.is_dir() or info.file_size <= 0 or info.file_size > max_bytes:
                raise OwnerError(f"Qualified ZIP member {member} is empty or exceeds its size bound")
            data = archive.read(info)
    except zipfile.BadZipFile:
        raise OwnerError("Qualified ZIP is malformed") from None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise OwnerError(f"Qualified ZIP member {member} is not UTF-8") from None


def _extract_images_archive(zip_path: Path, version: str, work_root: Path) -> tuple[Path, Path]:
    _ensure_local_dir(work_root, "Work directory")
    tmp_dir = Path(tempfile.mkdtemp(prefix="factorix-image-", dir=str(work_root)))
    tar_path = tmp_dir / f"factoriX-{version}-image.tar"
    member = f"FactoriX-{version}/images/factorix-images.tar.gz"
    try:
        with zipfile.ZipFile(zip_path) as archive:
            try:
                info = archive.getinfo(member)
            except KeyError:
                raise OwnerError("Qualified ZIP is missing the application image archive") from None
            if info.is_dir() or info.file_size <= 0:
                raise OwnerError("Qualified ZIP image archive entry is invalid")
            written = 0
            with archive.open(info) as raw_stream, gzip.GzipFile(fileobj=raw_stream, mode="rb") as compressed, tar_path.open("wb") as out:
                while chunk := compressed.read(4 * 1024 * 1024):
                    written += len(chunk)
                    if written > MAX_IMAGE_TAR_BYTES:
                        raise OwnerError("Decompressed image archive exceeds its size bound")
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
        if written <= 0:
            raise OwnerError("Decompressed image archive is empty")
        return tmp_dir, tar_path
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def publish_release(
    profile: str,
    version: str,
    *,
    approval: str | None = None,
    key_dir: str | os.PathLike[str] | None = None,
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    from . import channel_publish

    if profile not in PROFILES:
        raise OwnerError("Profile must be demo or staging")
    version = inventory.version_key(version)
    paths = resolve_paths(profile, key_dir=key_dir, state_root=state_root, work_root=work_root)
    _assert_distribution_config()
    output_root = _validate_remote_output_root(remote_root)
    channel = paths.channel

    # Local signing keys must be present; root.pem may be offline after initialization.
    present = _key_dir_entries(paths.key_dir)
    missing = [role for role in PUBLISH_ROLES if not present[role]]
    if missing:
        raise OwnerError("Missing signing key(s) for publish: " + ", ".join(missing))
    root_info = _root_info(paths)
    signer_ids = {role: _load_signer_key_id(paths.key_dir, role) for role in PUBLISH_ROLES}
    for role in PUBLISH_ROLES:
        if signer_ids[role] not in root_info["role_keyids"][role]:
            raise OwnerError(f"Signing key for role {role} is not authorized by the channel root")
    public_root = _ensure_public_root_copy(paths, root_info["bytes"])

    # Pull/verify VPS-qualified evidence into the local mirror; never fabricate PASS.
    mirror = _sync_release_mirror(output_root, version, paths)
    try:
        release = channel_publish.load_qualified_release(
            paths.release_root, version, platform="linux/amd64",
            staging_upgrade_only=channel == dist.PRIVATE_CHANNEL and mirror["entry"].get("platform_qualification", {}).get("windows") == "NOT_RUN",
        )
    except Exception as exc:
        raise OwnerError(f"Qualified release gate did not pass: {_safe_error(exc)}") from None
    if release.source_commit != mirror.get("source_commit"):
        raise OwnerError("Local qualified evidence source commit differs from VPS evidence")
    entry = mirror["entry"]
    entry_qualification = entry.get("platform_qualification") if isinstance(entry.get("platform_qualification"), dict) else {}
    if entry_qualification.get("windows") == "PASS":
        windows_receipt = entry.get("windows_qualification")
        if not isinstance(windows_receipt, dict):
            raise OwnerError(
                "Windows qualification is PASS without a verified acceptance receipt; "
                "import the real Windows acceptance report before publishing"
            )
        if (
            windows_receipt.get("zip_sha256") != release.sha256
            or windows_receipt.get("source_commit") != release.source_commit
            or windows_receipt.get("public_root_sha256") != root_info["sha256"]
            or windows_receipt.get("public_root_profile") != paths.profile
            or windows_receipt.get("public_root_channel") != paths.channel
        ):
            raise OwnerError(
                "Windows acceptance receipt is bound to a different ZIP, source commit, or public root/profile; "
                "rerun real Windows acceptance for this exact candidate"
            )

    preflight: dict[str, Any] | None = None
    pages_url = dist.PAGES_URL
    if channel == dist.PUBLIC_CHANNEL:
        preflight = dist.preflight_distribution()
        dist.require_internal_publish_ready(preflight)
        pages = (preflight.get("checks") or {}).get("pages") or {}
        html_url = pages.get("html_url")
        if isinstance(html_url, str) and html_url.startswith(dist.PAGES_URL.rstrip("/")):
            pages_url = html_url if html_url.endswith("/") else html_url + "/"
    else:
        staging_preflight = dist.preflight_distribution()
        facts = staging_preflight.get("checks", {})
        package = facts.get("staging_package", {})
        if (staging_preflight.get("ok") is not True or facts.get("authenticated_login") != dist.OWNER
                or not (package.get("exists") is False or package.get("visibility") == "private")):
            raise OwnerError("Verify the owner and private staging package before pushing any test image")

    binding = _approval_binding(release, root_info, channel)
    approval_phrase = _approval_phrase(channel, version, binding)
    if channel == dist.PUBLIC_CHANNEL:
        if approval is None:
            _prompt_confirmation(approval_phrase, binding)
        elif not isinstance(approval, str) or approval.strip() != approval_phrase:
            print("FactoriX publish candidate (no remote operation performed yet):", file=sys.stderr)
            print(json.dumps(binding, ensure_ascii=False, indent=2, sort_keys=True), file=sys.stderr)
            if isinstance(approval, str) and not approval.strip():
                print(f"Approval required. To approve this exact candidate, rerun with:\n{approval_phrase}", file=sys.stderr)
            else:
                print("Approval phrase did not match the exact required candidate phrase.", file=sys.stderr)
            raise OwnerError("Publish cancelled: exact owner confirmation was not provided; no remote operation was performed")
    else:
        print(
            json.dumps(
                {
                    "candidate": binding,
                    "visibility": "private-staging",
                    "note": "Staging publish is private/local-only; no GitHub Release or Pages publication occurs.",
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
            file=sys.stderr,
        )

    # Re-check the exact bytes immediately before any external mutation.
    if _sha256_file(release.zip_path) != release.sha256:
        raise OwnerError("Qualified ZIP changed after verification; refusing to publish")
    if _root_info(paths)["bytes"] != root_info["bytes"]:
        raise OwnerError("Channel root changed after candidate approval; refusing to publish")

    tmp_dir: Path | None = None
    try:
        tmp_dir, tar_path = _extract_images_archive(release.zip_path, version, paths.work_root)
        image_result = dist.push_image_archive(
            channel,
            version,
            tar_path,
            expected_config_digest=release.oci_config_identity,
            source_commit=release.source_commit,
        )
        if channel == dist.PRIVATE_CHANNEL:
            dist.verify_anonymous_ghcr_access(
                channel,
                image_result["manifest_digest"],
                expected_config_digest=release.oci_config_identity,
                version=version,
                source_commit=release.source_commit,
                expect_public=False,
            )
        else:
            visibility = dist.ensure_public_package()
            image_result["visibility"] = visibility
            dist.verify_anonymous_ghcr_access(
                channel,
                image_result["manifest_digest"],
                expected_config_digest=release.oci_config_identity,
                version=version,
                source_commit=release.source_commit,
                expect_public=True,
            )
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    publish_args = [
        "--output-root",
        str(paths.release_root),
        "publish",
        "--version",
        version,
        "--channel",
        channel,
        "--platform",
        "linux/amd64",
        "--oci-manifest-digest",
        image_result["manifest_digest"],
        "--repository",
        str(paths.repo_root),
        "--targets-key",
        str(paths.key_dir / "targets.pem"),
        "--snapshot-key",
        str(paths.key_dir / "snapshot.pem"),
        "--timestamp-key",
        str(paths.key_dir / "timestamp.pem"),
    ]
    if channel == dist.PRIVATE_CHANNEL and entry_qualification.get("windows") == "NOT_RUN":
        publish_args.append("--staging-upgrade-only")
    if paths.profile == "demo":
        for role in PUBLISH_ROLES:
            publish_args.extend([f"--{role}-ttl-seconds", str(DEMO_TTL_SECONDS[role])])
    publish_args.append("--apply")
    publish_result = _run_local_cli(publish_args, timeout=1800)
    if not isinstance(publish_result, dict) or publish_result.get("status") not in {"published", "unchanged"}:
        raise OwnerError("Local signing publish did not return a published/unchanged result")
    if publish_result.get("channel") != channel or publish_result.get("version") not in (version, None):
        raise OwnerError("Local signing publish result did not match the requested channel/version")

    _ensure_local_dir(paths.exports, "Export directory")
    export_name = f"{paths.profile}-{version}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
    export_dir = paths.exports / export_name
    export_result = _run_local_cli(
        [
            "channel",
            "export-pages",
            "--repository",
            str(paths.repo_root),
            "--channel",
            channel,
            "--root",
            str(public_root),
            "--output",
            str(export_dir),
        ],
        timeout=600,
    )
    if (
        not isinstance(export_result, dict)
        or export_result.get("status") != "exported"
        or export_result.get("channel") != channel
        or export_result.get("artifact_copied") is not False
    ):
        raise OwnerError("Metadata-only export did not return the expected verified result")

    release_result: dict[str, Any] | None = None
    pages_result: dict[str, Any] | None = None
    if channel == dist.PRIVATE_CHANNEL:
        scan = dist.scan_export_for_transfer(export_dir, channel)
        pages_result = {
            "published": False,
            "reason": "staging metadata stays private and exported locally only",
            "export_dir": str(export_dir),
            "file_count": scan["file_count"],
            "files": scan["files"],
        }
    else:
        release_notes_original = _extract_zip_text(release.zip_path, f"FactoriX-{version}/RELEASE-NOTES.md")
        verified = _verify_qualified_zip_for_owner(release.zip_path)
        if verified.zip_sha256 != release.sha256 or verified.manifest["capabilities"]["ota"] is not True:
            raise OwnerError("Public media must match the approved OTA-enabled package")
        notes_dir = _ensure_local_dir(paths.receipts / "release-assets" / version, "Release asset directory")
        notes_name = f"FactoriX-{version}-RELEASE-NOTES.md"
        aliases = _export_installer_aliases(release.zip_path, verified, notes_dir)
        assets = [Path(aliases[platform]) for platform in ("windows", "linux")]
        assets.extend([_sidecar_path(path) for path in assets])
        assets.append(Path(aliases["readme"]))
        preview = dist.INTERNAL_RELEASE_MARKER if "-" in version else "FactoriX IIoT Platform — Demo Preview"
        notes_text = (
            release_notes_original.rstrip()
            + "\n\n---\n\n"
            + f"**{preview}**\n\n"
            + f"- Version: `{version}`\n"
            + f"- Source commit: `{release.source_commit}`\n"
            + f"- ZIP SHA-256: `{release.sha256}`\n"
            + f"- GHCR image: `{image_result['reference']}`\n"
            + f"- Public root SHA-256: `{root_info['sha256']}`\n"
            + f"- Distribution repository: `{dist.DISTRIBUTION_REPOSITORY}` (branch `{dist.DISTRIBUTION_BRANCH}`)\n"
            + "\nUse Administration → Software Updates for signed updates. Third-party notices are inside the installer.\n"
        )
        notes_path = notes_dir / notes_name
        _write_atomic(notes_path, notes_text.encode("utf-8"))
        release_result = dist.ensure_github_release(
            version,
            source_commit=release.source_commit,
            notes_path=notes_path,
            asset_paths=assets,
            notes_text=notes_text,
        )
        pages_result = dist.publish_pages_directory(
            channel,
            export_dir,
            work_dir=paths.work_root,
            version=version,
            pages_url=pages_url,
        )

    result = {
        "action": "publish-release",
        "profile": paths.profile,
        "channel": channel,
        "version": version,
        "status": "published",
        "candidate": binding,
        "approval_phrase": approval_phrase if channel == dist.PUBLIC_CHANNEL else None,
        "owner_confirmation_required": channel == dist.PUBLIC_CHANNEL,
        "image": image_result,
        "tuf_publish": publish_result,
        "export": export_result,
        "github_release": release_result,
        "pages": pages_result,
        "public_root": {
            "path": str(public_root),
            "sha256": root_info["sha256"],
            "role_keyids": root_info["role_keyids"],
        },
        "distribution_preflight": preflight,
        "private_key_exported": False,
        "published_at": utc_now_iso(),
    }
    receipt_name = f"publish-{paths.profile}-{version}.json"
    result["receipt"] = str(_write_receipt(paths, receipt_name, result))
    return result


# --------------------------------------------------------------------------- refresh
def _refresh_roles(paths: ReleasePaths, *, within_days: int, now: datetime | None) -> tuple[list[str], dict[str, Any], list[str]]:
    state = _metadata_state(paths)
    now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    horizon = now_dt + timedelta(days=within_days)
    warnings: list[str] = []
    expiries = state["expiries"]
    parsed = {role: _parse_timestamp(value) for role, value in expiries.items()}
    if parsed.get("root") is None:
        raise OwnerError("Root metadata expiry is missing or malformed")
    if parsed["root"] <= horizon:
        warnings.append(
            f"Root metadata expires at {expiries['root']}; root rotation/offline procedure is required and was not performed"
        )
    roles: list[str] = []
    if parsed.get("targets") is None or parsed.get("snapshot") is None or parsed.get("timestamp") is None:
        raise OwnerError("Channel metadata chain is incomplete")
    if parsed["targets"] <= horizon:
        roles = ["targets", "snapshot", "timestamp"]
    elif parsed["snapshot"] <= horizon:
        roles = ["snapshot", "timestamp"]
    elif parsed["timestamp"] <= horizon:
        roles = ["timestamp"]
    return roles, state, warnings


def refresh_metadata(
    profile: str = "demo",
    *,
    within_days: int = 7,
    now: datetime | None = None,
    key_dir: str | os.PathLike[str] | None = None,
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    if profile not in PROFILES:
        raise OwnerError("Profile must be demo or staging")
    if isinstance(within_days, bool) or not isinstance(within_days, int) or not (1 <= within_days <= 365):
        raise OwnerError("within-days must be an integer from 1 to 365")
    paths = resolve_paths(profile, key_dir=key_dir, state_root=state_root, work_root=work_root)
    _assert_distribution_config()
    channel = paths.channel
    present = _key_dir_entries(paths.key_dir)
    missing = [role for role in PUBLISH_ROLES if not present[role]]
    if missing:
        raise OwnerError("Missing signing key(s) for refresh: " + ", ".join(missing))
    root_info = _root_info(paths)
    public_root = _ensure_public_root_copy(paths, root_info["bytes"])
    roles, before_state, warnings = _refresh_roles(paths, within_days=within_days, now=now)

    preflight: dict[str, Any] | None = None
    pages_url = dist.PAGES_URL
    if channel == dist.PUBLIC_CHANNEL:
        preflight = dist.preflight_distribution()
        dist.require_internal_publish_ready(preflight)
        pages = (preflight.get("checks") or {}).get("pages") or {}
        html_url = pages.get("html_url")
        if isinstance(html_url, str) and html_url.startswith(dist.PAGES_URL.rstrip("/")):
            pages_url = html_url if html_url.endswith("/") else html_url + "/"

    if not roles:
        result = {
            "action": "refresh-ota-metadata",
            "profile": paths.profile,
            "channel": channel,
            "status": "unchanged",
            "refreshed_roles": [],
            "metadata_versions": before_state["versions"],
            "expiries": before_state["expiries"],
            "warnings": warnings,
            "root_modified": False,
            "distribution_preflight": preflight,
            "refreshed_at": utc_now_iso(),
        }
        result["receipt"] = str(_write_receipt(paths, f"refresh-{paths.profile}.json", result))
        return result

    refresh_args = [
        "channel",
        "refresh",
        "--repository",
        str(paths.repo_root),
        "--channel",
        channel,
        "--targets-key",
        str(paths.key_dir / "targets.pem"),
        "--snapshot-key",
        str(paths.key_dir / "snapshot.pem"),
        "--timestamp-key",
        str(paths.key_dir / "timestamp.pem"),
    ]
    for role in roles:
        refresh_args.extend(["--role", role])
    refresh_args.append("--apply")
    if now is not None:
        refresh_args.extend(["--now", now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")])
    if paths.profile == "demo":
        for role in PUBLISH_ROLES:
            if role in roles:
                refresh_args.extend([f"--{role}-ttl-seconds", str(DEMO_TTL_SECONDS[role])])
    refresh_result = _run_local_cli(refresh_args, timeout=900)
    if not isinstance(refresh_result, dict) or refresh_result.get("status") not in {"refreshed", "planned"}:
        raise OwnerError("Refresh CLI did not return the expected refreshed result")
    if refresh_result.get("status") != "refreshed":
        raise OwnerError("Refresh CLI did not apply the requested metadata refresh")
    after_state = _metadata_state(paths)
    if after_state["root_doc"] != before_state["root_doc"]:
        raise OwnerError("Root metadata changed during refresh; root rotation is not automated")

    export_result: dict[str, Any] | None = None
    pages_result: dict[str, Any] | None = None
    if channel == dist.PRIVATE_CHANNEL:
        _ensure_local_dir(paths.exports, "Export directory")
        export_dir = paths.exports / f"{paths.profile}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
        export_result = _run_local_cli(
            [
                "channel",
                "export-pages",
                "--repository",
                str(paths.repo_root),
                "--channel",
                channel,
                "--root",
                str(public_root),
                "--output",
                str(export_dir),
            ],
            timeout=600,
        )
        scan = dist.scan_export_for_transfer(export_dir, channel)
        pages_result = {
            "published": False,
            "reason": "staging metadata stays private and exported locally only",
            "export_dir": str(export_dir),
            "file_count": scan["file_count"],
        }
    else:
        # Only export when a release pointer exists; an initialized-only channel has nothing to serve yet.
        timestamp_doc = after_state["timestamp_doc"]
        snapshot_doc = after_state["snapshot_doc"]
        targets_doc = after_state["targets_doc"]
        exportable = (
            isinstance(targets_doc, dict)
            and isinstance(snapshot_doc, dict)
            and isinstance(timestamp_doc, dict)
            and bool((targets_doc.get("signed") or {}).get("targets"))
        )
        if exportable:
            _ensure_local_dir(paths.exports, "Export directory")
            export_dir = paths.exports / f"{paths.profile}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
            export_result = _run_local_cli(
                [
                    "channel",
                    "export-pages",
                    "--repository",
                    str(paths.repo_root),
                    "--channel",
                    channel,
                    "--root",
                    str(public_root),
                    "--output",
                    str(export_dir),
                ],
                timeout=600,
            )
            pages_result = dist.publish_pages_directory(
                channel,
                export_dir,
                work_dir=paths.work_root,
                version=None,
                pages_url=pages_url,
            )
        else:
            warnings.append("Internal channel has no published release pointer yet; metadata refreshed locally only")

    result = {
        "action": "refresh-ota-metadata",
        "profile": paths.profile,
        "channel": channel,
        "status": "refreshed",
        "refreshed_roles": roles,
        "refresh": refresh_result,
        "metadata_versions": after_state["versions"],
        "expiries": after_state["expiries"],
        "warnings": warnings,
        "root_modified": False,
        "export": export_result,
        "pages": pages_result,
        "distribution_preflight": preflight,
        "refreshed_at": utc_now_iso(),
    }
    result["receipt"] = str(_write_receipt(paths, f"refresh-{paths.profile}.json", result))
    return result


# --------------------------------------------------------------------------- Windows real acceptance evidence
def validate_windows_acceptance_report(
    report: Any,
    *,
    version: str,
    zip_sha256: str,
    source_commit: str,
    manifest: Mapping[str, Any],
    zip_name: str | None = None,
    zip_size: int | None = None,
) -> dict[str, Any]:
    """Verify fields of a native Windows validation.accept() report before importing PASS."""
    from . import validation

    if not isinstance(report, dict):
        raise OwnerError("Windows acceptance report must be a JSON object")
    if report.get("schema_version") != 1 or report.get("tool") != "tools.release.validation":
        raise OwnerError("Windows acceptance report has an unexpected schema/tool identity")
    if report.get("status") != "PASS":
        raise OwnerError(f"Windows acceptance report status is {report.get('status')!r}, not PASS")
    platform_info = report.get("platform")
    if not isinstance(platform_info, dict):
        raise OwnerError("Windows acceptance report platform block is missing")
    if platform_info.get("os") != "windows" or platform_info.get("qualification_platform", "windows") != "windows":
        raise OwnerError("Acceptance report was not produced by the Windows qualification runner")
    if not str(platform_info.get("platform", "")).lower().startswith("windows"):
        raise OwnerError("Acceptance report platform does not identify Windows")
    qualification = report.get("platform_qualification")
    if not isinstance(qualification, dict):
        raise OwnerError("Windows acceptance report qualification block is missing")
    if qualification.get("windows") != "PASS" or qualification.get("linux") != "NOT_RUN":
        raise OwnerError("Windows acceptance report qualification must be windows=PASS with linux=NOT_RUN")
    package = report.get("package")
    if not isinstance(package, dict):
        raise OwnerError("Windows acceptance report package block is missing")
    if package.get("sha256") != zip_sha256:
        raise OwnerError("Windows acceptance report ZIP SHA-256 does not match the qualified candidate")
    if package.get("version") != version or package.get("source_commit") != source_commit:
        raise OwnerError("Windows acceptance report version/source commit does not match the qualified candidate")
    if package.get("profile") != "online":
        raise OwnerError("Windows acceptance report is not for the online package profile")
    if zip_name is not None:
        reported_path = str(package.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1]
        if reported_path != zip_name:
            raise OwnerError("Windows acceptance report names a different installer ZIP file")
    if zip_size is not None and package.get("size_bytes") != zip_size:
        raise OwnerError("Windows acceptance report ZIP size does not match the qualified candidate")
    reported_manifest = package.get("manifest")
    if not isinstance(reported_manifest, dict) or reported_manifest != dict(manifest):
        raise OwnerError("Windows acceptance report packaged manifest does not match the qualified ZIP manifest")
    digests = report.get("digests")
    if isinstance(digests, dict) and digests.get("zip_sha256") not in (None, zip_sha256):
        raise OwnerError("Windows acceptance report digests.zip_sha256 does not match the qualified candidate")
    gates = report.get("gates")
    if not isinstance(gates, list) or not gates:
        raise OwnerError("Windows acceptance report gates are missing")
    by_id: dict[str, dict[str, Any]] = {}
    for gate in gates:
        if not isinstance(gate, dict) or not isinstance(gate.get("id"), str):
            raise OwnerError("Windows acceptance report contains a malformed gate entry")
        if gate["id"] in by_id:
            raise OwnerError("Windows acceptance report contains duplicate gate IDs")
        by_id[gate["id"]] = gate
    required_windows = {
        gate_id
        for gate_id, _title, platforms, required in validation.GATE_DEFS
        if "windows" in platforms and required
    }
    for gate_id in sorted(required_windows):
        gate = by_id.get(gate_id)
        if gate is None or gate.get("status") != "PASS":
            raise OwnerError(f"Windows acceptance required gate {gate_id} is missing or not PASS")
    summary = report.get("summary")
    if not isinstance(summary, dict):
        raise OwnerError("Windows acceptance report summary is missing")
    if summary.get("failed") not in (0, None) or summary.get("blocked") not in (0, None) or summary.get("required_unmet") not in ([], None):
        raise OwnerError("Windows acceptance report summary contains unmet required gates")
    return {
        "required_windows_gates": len(required_windows),
        "passed_gates": sum(1 for gate in gates if gate.get("status") == "PASS"),
        "platform": platform_info,
        "started_at": report.get("started_at"),
        "finished_at": report.get("finished_at"),
    }


def _record_windows_evidence_remote(
    output_root: str | os.PathLike[str],
    version: str,
    zip_sha256: str,
    source_commit: str,
    envelope_bytes: bytes,
) -> dict[str, Any]:
    """VPS-side verification/import of a Windows acceptance receipt; never reads signing keys."""
    from . import channel as ch
    from . import packaging

    version = inventory.version_key(version)
    if not isinstance(zip_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", zip_sha256):
        raise OwnerError("ZIP SHA-256 for Windows evidence is invalid")
    if not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise OwnerError("Source commit for Windows evidence is invalid")
    if len(envelope_bytes) <= 0 or len(envelope_bytes) > 16 * 1024 * 1024:
        raise OwnerError("Windows evidence envelope is empty or exceeds its size bound")
    output = _require_abs_path(output_root, "VPS output root")
    if not output.is_dir() or _is_reparse(output):
        raise OwnerError("VPS release output root does not exist or is unsafe")
    try:
        envelope = json.loads(envelope_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise OwnerError("Windows evidence envelope is not valid JSON") from None
    if (
        not isinstance(envelope, dict)
        or envelope.get("schema_version") != 1
        or envelope.get("kind") != "factorix-windows-acceptance-evidence"
    ):
        raise OwnerError("Windows evidence envelope has an unexpected schema")
    if envelope.get("version") != version or envelope.get("zip_sha256") != zip_sha256 or envelope.get("source_commit") != source_commit:
        raise OwnerError("Windows evidence envelope does not match the requested candidate binding")
    public_root = envelope.get("public_root")
    if (
        not isinstance(public_root, dict)
        or not isinstance(public_root.get("sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", public_root["sha256"])
        or public_root.get("profile") not in ("demo", "staging")
        or public_root.get("channel") not in ("internal", "staging")
    ):
        raise OwnerError("Windows evidence envelope lacks a valid public root binding")
    report = envelope.get("report")
    if not isinstance(report, dict):
        raise OwnerError("Windows evidence envelope lacks the acceptance report")

    try:
        with inventory.locked(output):
            index = inventory.read_index(output)
            entry = index["releases"].get(version)
            if not isinstance(entry, dict) or entry.get("state") != "qualified":
                raise OwnerError("Release index entry is missing or not qualified")
            if entry.get("sha256") != zip_sha256 or entry.get("source_commit") != source_commit:
                raise OwnerError("Release index entry does not match the Windows evidence binding")
            qualification = dict(entry.get("platform_qualification") or {})
            if qualification.get("linux") != "PASS":
                raise OwnerError("Linux qualification is not PASS; Windows evidence cannot qualify the release alone")
            qualified = output / "qualified" / version
            if _is_reparse(qualified) or not qualified.is_dir():
                raise OwnerError("Qualified release directory is missing or unsafe")
            zip_name = f"FactoriX-{version}-linux-amd64-online.zip"
            zip_path = qualified / zip_name
            if _is_reparse(zip_path) or not zip_path.is_file():
                raise OwnerError("Qualified ZIP is missing or unsafe")
            try:
                verified = _verify_qualified_zip_for_owner(zip_path)
            except Exception as exc:
                raise OwnerError(f"Qualified ZIP verification failed: {_safe_error(exc)}") from None
            if verified.zip_sha256 != zip_sha256:
                raise OwnerError("Qualified ZIP bytes do not match the release index SHA-256")
            if verified.manifest.get("version") != version or verified.manifest.get("source_commit") != source_commit:
                raise OwnerError("Qualified ZIP manifest does not match the release binding")
            if verified.manifest.get("schema_version") != 2:
                raise OwnerError("Windows evidence import requires the online package manifest")
            summary = validate_windows_acceptance_report(
                report,
                version=version,
                zip_sha256=zip_sha256,
                source_commit=source_commit,
                manifest=verified.manifest,
                zip_name=zip_name,
                zip_size=verified.zip_length,
            )
            report_sha = _sha256_bytes(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            prior_windows = entry.get("windows_qualification")
            status = "recorded"
            if (
                qualification.get("windows") == "PASS"
                and isinstance(prior_windows, dict)
                and prior_windows.get("report_sha256") == report_sha
                and prior_windows.get("public_root_sha256") == public_root["sha256"]
            ):
                status = "unchanged"
            evidence_dir = _ensure_local_dir(output / "evidence" / "windows", "Evidence directory")
            evidence_name = f"{version}-{zip_sha256[:16]}-{report_sha[:16]}.json"
            evidence_path = evidence_dir / evidence_name
            evidence_payload = {
                "schema_version": 1,
                "kind": "factorix-windows-acceptance-evidence-record",
                "version": version,
                "source_commit": source_commit,
                "zip_sha256": zip_sha256,
                "report_sha256": report_sha,
                "public_root": public_root,
                "validation": summary,
                "envelope": envelope,
                "recorded_at": utc_now_iso(),
            }
            if evidence_path.exists():
                if _is_reparse(evidence_path) or not evidence_path.is_file():
                    raise OwnerError("Existing evidence path is unsafe")
            else:
                _write_json_atomic(evidence_path, evidence_payload)
            qualification["windows"] = "PASS"
            entry["platform_qualification"] = qualification
            entry["windows_qualification"] = {
                "tool": "tools.release.validation",
                "status": "PASS",
                "zip_sha256": zip_sha256,
                "source_commit": source_commit,
                "report_sha256": report_sha,
                "public_root_sha256": public_root["sha256"],
                "public_root_profile": public_root["profile"],
                "public_root_channel": public_root["channel"],
                "evidence_path": str(evidence_path),
                "recorded_at": evidence_payload["recorded_at"],
            }
            index["releases"][version] = entry
            inventory.write_index(output, index)
            return {
                "status": status,
                "version": version,
                "zip_sha256": zip_sha256,
                "source_commit": source_commit,
                "report_sha256": report_sha,
                "public_root_sha256": public_root["sha256"],
                "platform_qualification": qualification,
                "evidence_path": str(evidence_path),
                "windows_qualification": entry["windows_qualification"],
                "recorded_at": evidence_payload["recorded_at"],
            }
    except OwnerError:
        raise
    except Exception as exc:
        raise OwnerError(f"Windows evidence import failed: {_safe_error(exc)}") from None


def import_windows_evidence(
    profile: str,
    version: str,
    report_path: str | os.PathLike[str],
    *,
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    from . import channel as ch
    from . import packaging

    if profile not in PROFILES:
        raise OwnerError("Profile must be demo or staging")
    version = inventory.version_key(version)
    paths = resolve_paths(profile, state_root=state_root, work_root=work_root)
    output_root = _validate_remote_output_root(remote_root)
    report_file = _require_abs_path(report_path, "Windows acceptance report path")
    if _is_reparse(report_file) or not report_file.is_file():
        raise OwnerError("Windows acceptance report must be an existing regular file")
    if report_file.stat().st_size <= 0 or report_file.stat().st_size > 8 * 1024 * 1024:
        raise OwnerError("Windows acceptance report is empty or exceeds its size bound")
    try:
        report = json.loads(report_file.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise OwnerError("Windows acceptance report is not valid JSON") from None
    root_info = _root_info(paths)
    mirror = _sync_release_mirror(output_root, version, paths)
    entry = mirror["entry"]
    zip_path = mirror["zip_path"]
    try:
        verified = _verify_qualified_zip_for_owner(zip_path)
    except Exception as exc:
        raise OwnerError(f"Local qualified ZIP verification failed: {_safe_error(exc)}") from None
    if verified.zip_sha256 != entry.get("sha256") or verified.zip_sha256 != mirror["sha256"]:
        raise OwnerError("Local qualified ZIP SHA-256 differs from VPS release evidence")
    zip_name = f"FactoriX-{version}-linux-amd64-online.zip"
    summary = validate_windows_acceptance_report(
        report,
        version=version,
        zip_sha256=verified.zip_sha256,
        source_commit=mirror["source_commit"],
        manifest=verified.manifest,
        zip_name=zip_name,
        zip_size=verified.zip_length,
    )
    envelope = {
        "schema_version": 1,
        "kind": "factorix-windows-acceptance-evidence",
        "version": version,
        "source_commit": mirror["source_commit"],
        "zip_sha256": verified.zip_sha256,
        "public_root": {
            "profile": paths.profile,
            "channel": paths.channel,
            "sha256": root_info["sha256"],
            "root_keyids": list(root_info["root_keyids"]),
        },
        "report": report,
        "validation": summary,
        "recorded_at": utc_now_iso(),
    }
    envelope_bytes = json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(envelope_bytes) > 16 * 1024 * 1024:
        raise OwnerError("Windows evidence envelope exceeds its size bound")
    remote_args = [
        REMOTE_PYTHON,
        "-B",
        "-m",
        "tools.release.owner",
        "record-windows-evidence",
        "--output-root",
        output_root,
        "--version",
        version,
        "--zip-sha256",
        verified.zip_sha256,
        "--source-commit",
        mirror["source_commit"],
    ]
    remote = _exec(_ssh_argv(remote_args), input_bytes=envelope_bytes, timeout=900)
    if remote["returncode"] != 0:
        err = dist.scrub_text(remote["stderr"] or remote["stdout"] or b"")
        raise OwnerError(f"VPS Windows evidence import failed: {err or 'exit ' + str(remote['returncode'])}")
    remote_result = _parse_json_output(remote["stdout"] or b"", label="VPS Windows evidence import")
    if not isinstance(remote_result, dict) or remote_result.get("status") not in {"recorded", "unchanged"}:
        raise OwnerError("VPS Windows evidence import did not return the expected result")
    updated = _sync_release_mirror(output_root, version, paths)
    receipt = {
        "action": "import-windows-evidence",
        "status": remote_result["status"],
        "profile": paths.profile,
        "channel": paths.channel,
        "version": version,
        "source_commit": mirror["source_commit"],
        "zip_sha256": verified.zip_sha256,
        "public_root": envelope["public_root"],
        "report_path": str(report_file),
        "report_sha256": remote_result.get("report_sha256"),
        "validation_summary": summary,
        "remote": remote_result,
        "platform_qualification": updated["entry"].get("platform_qualification"),
        "windows_qualification": updated["entry"].get("windows_qualification"),
        "local_zip": str(updated["zip_path"]),
        "imported_at": utc_now_iso(),
    }
    receipt_path = _write_receipt(paths, f"windows-{version}.json", receipt)
    return {**receipt, "receipt": str(receipt_path)}


def accept_windows_installer(
    profile: str,
    version: str,
    *,
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    """Run the real native Windows validation.accept() and import only a verified PASS."""
    from . import packaging
    from . import report as release_report
    from . import validation

    if sys.platform != "win32" or os.name != "nt":
        raise OwnerError("Windows installer acceptance must run natively on Windows")
    if profile not in PROFILES:
        raise OwnerError("Profile must be demo or staging")
    version = inventory.version_key(version)
    paths = resolve_paths(profile, state_root=state_root, work_root=work_root)
    output_root = _validate_remote_output_root(remote_root)
    mirror = _sync_release_mirror(output_root, version, paths)
    zip_path = mirror["zip_path"]
    try:
        verified = _verify_qualified_zip_for_owner(zip_path)
    except Exception as exc:
        raise OwnerError(f"Local qualified ZIP verification failed: {_safe_error(exc)}") from None
    if (verified.zip_sha256 != mirror["sha256"] or verified.manifest.get("source_commit") != mirror["source_commit"]
            or verified.manifest.get("version") != version):
        raise OwnerError("Local qualified ZIP differs from VPS evidence")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    scratch = paths.work_root / "acceptance" / f"{version}-{stamp}-{secrets.token_hex(4)}"
    _ensure_local_dir(paths.work_root / "acceptance", "Acceptance root")
    report_dir = paths.receipts / "windows-acceptance" / f"{version}-{stamp}-{secrets.token_hex(4)}"
    _ensure_local_dir(report_dir, "Acceptance report directory")
    report = validation.accept(zip_path, scratch, verified.manifest)
    release_report.write_reports(report_dir, report)
    report_json = report_dir / release_report.JSON_NAME
    report_md = report_dir / release_report.MARKDOWN_NAME
    if not isinstance(report, dict) or report.get("status") != "PASS":
        raise OwnerError(
            f"Windows acceptance did not PASS (status={report.get('status') if isinstance(report, dict) else 'UNKNOWN'}); "
            f"evidence was not imported. Reports: {report_json}, {report_md}"
        )
    if _is_reparse(report_json) or not report_json.is_file():
        raise OwnerError("Acceptance report JSON was not written safely")
    if verified.manifest.get("capabilities", {}).get("ota") is False:
        summary = validate_windows_acceptance_report(
            report, version=version, zip_sha256=verified.zip_sha256, source_commit=mirror["source_commit"],
            manifest=verified.manifest, zip_name=zip_path.name, zip_size=verified.zip_length,
        )
        receipt = {
            "action": "accept-windows", "status": "PASS", "mode": "installer-only", "version": version,
            "zip_sha256": verified.zip_sha256, "source_commit": mirror["source_commit"],
            "report_sha256": _sha256_bytes(json.dumps(report, ensure_ascii=False, sort_keys=True,
                                                          separators=(",", ":")).encode("utf-8")),
            "report_json": str(report_json), "report_md": str(report_md), "validation": summary,
        }
        # Installer-only receipts never participate in the legacy OTA publisher's inventory or import.
        receipt_path = _write_receipt(paths, f"windows-installer-only-{version}.json", receipt)
        return {**receipt, "receipt": str(receipt_path), "scratch": str(scratch)}
    imported = import_windows_evidence(
        profile,
        version,
        report_json,
        state_root=state_root,
        work_root=work_root,
        remote_root=remote_root,
    )
    return {
        "action": "accept-windows",
        "status": "PASS",
        "profile": profile,
        "version": version,
        "report_json": str(report_json),
        "report_md": str(report_md),
        "scratch": str(scratch),
        "import": imported,
    }


# --------------------------------------------------------------------------- view / verify
def _profile_status(profile: str, *, state_root: str | os.PathLike[str] | None = None, work_root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    paths = resolve_paths(profile, state_root=state_root, work_root=work_root)
    key_files = {role: (paths.key_dir / f"{role}.pem").exists() for role in ROLES}
    info: dict[str, Any] = {
        "profile": profile,
        "channel": paths.channel,
        "key_dir": str(paths.key_dir),
        "key_files_present": key_files,
        "repository": str(paths.repo_root),
    }
    try:
        root = _root_info(paths)
        state = _metadata_state(paths)
        public_copy = paths.public_roots / f"{profile}-root.json"
        warnings: list[str] = []
        now_dt = datetime.now(timezone.utc)
        horizon = now_dt + timedelta(days=7)
        for role, value in state["expiries"].items():
            parsed = _parse_timestamp(value)
            if parsed is None:
                warnings.append(f"{role} expiry missing or malformed")
            elif parsed <= horizon:
                warnings.append(f"{role} metadata expires at {value}")
        info.update(
            {
                "initialized": True,
                "metadata_versions": state["versions"],
                "expiries": state["expiries"],
                "root_sha256": root["sha256"],
                "root_keyids": root["root_keyids"],
                "role_keyids": root["role_keyids"],
                "public_root_copy": str(public_copy),
                "public_root_copy_matches": public_copy.exists() and public_copy.read_bytes() == root["bytes"],
                "warnings": warnings,
            }
        )
    except OwnerError as exc:
        info.update({"initialized": (paths.repo_root / paths.channel / "metadata" / "root.json").exists(), "error": _safe_error(exc)})
    return info


def view_release_output(
    *,
    state_root: str | os.PathLike[str] | None = None,
    work_root: str | os.PathLike[str] | None = None,
    remote_root: str | None = None,
) -> dict[str, Any]:
    profiles = {profile: _profile_status(profile, state_root=state_root, work_root=work_root) for profile in ("demo", "staging")}
    output: dict[str, Any] = {
        "action": "view-release-output",
        "distribution": {
            "distribution_repository": dist.DISTRIBUTION_REPOSITORY,
            "distribution_branch": dist.DISTRIBUTION_BRANCH,
            "source_repository": dist.SOURCE_REPOSITORY,
            "pages_url": dist.PAGES_URL,
            "package_staging": dist.PACKAGE_STAGING,
            "package_internal": dist.PACKAGE_INTERNAL,
        },
        "profiles": profiles,
    }
    try:
        validated_root = _validate_remote_output_root(remote_root)
        index = _remote_release_index(validated_root)
        output["remote"] = {"status": "ok", "output_root": validated_root, "releases": index["releases"]}
    except Exception as exc:
        output["remote"] = {"status": "unavailable", "error": _safe_error(exc)}
    return output


def verify_installer(package: str | os.PathLike[str]) -> dict[str, Any]:
    path = _require_abs_path(package, "Installer ZIP path")
    if _is_reparse(path) or not path.is_file():
        raise OwnerError("Installer ZIP path must be an existing regular file")
    result = _run_local_cli(["verify", "--package", str(path)], timeout=600)
    return {"action": "verify-installer", "package": str(path), "verified": True, "manifest": result}


# --------------------------------------------------------------------------- CLI
def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -B -m tools.release.owner")
    sub = p.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--profile", choices=sorted(PROFILES), default="demo")
    p_init.add_argument("--key-dir")
    p_init.add_argument("--state-root")
    p_init.add_argument("--work-root")

    p_build = sub.add_parser("build")
    p_build.add_argument("--version", required=True)
    p_build.add_argument("--ref", default="HEAD")
    p_build.add_argument("--state-root")
    p_build.add_argument("--work-root")
    p_build.add_argument("--remote-root")
    p_build.add_argument("--export-dir")
    p_build.add_argument("--rebuild-from-sha256")

    p_publish = sub.add_parser("publish")
    p_publish.add_argument("--profile", choices=sorted(PROFILES), required=True)
    p_publish.add_argument("--version", required=True)
    p_publish.add_argument("--approval")
    p_publish.add_argument("--key-dir")
    p_publish.add_argument("--state-root")
    p_publish.add_argument("--work-root")
    p_publish.add_argument("--remote-root")

    p_refresh = sub.add_parser("refresh")
    p_refresh.add_argument("--profile", choices=sorted(PROFILES), default="demo")
    p_refresh.add_argument("--within-days", type=int, default=7)
    p_refresh.add_argument("--key-dir")
    p_refresh.add_argument("--state-root")
    p_refresh.add_argument("--work-root")

    p_view = sub.add_parser("view")
    p_view.add_argument("--state-root")
    p_view.add_argument("--work-root")
    p_view.add_argument("--remote-root")

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--package", required=True)

    p_import = sub.add_parser("import-windows-evidence")
    p_import.add_argument("--profile", choices=sorted(PROFILES), default="demo")
    p_import.add_argument("--version", required=True)
    p_import.add_argument("--report", required=True)
    p_import.add_argument("--state-root")
    p_import.add_argument("--work-root")
    p_import.add_argument("--remote-root")

    p_accept = sub.add_parser("accept-windows")
    p_accept.add_argument("--profile", choices=sorted(PROFILES), default="demo")
    p_accept.add_argument("--version", required=True)
    p_accept.add_argument("--state-root")
    p_accept.add_argument("--work-root")
    p_accept.add_argument("--remote-root")

    p_record = sub.add_parser("record-windows-evidence")
    p_record.add_argument("--output-root", required=True)
    p_record.add_argument("--version", required=True)
    p_record.add_argument("--zip-sha256", required=True)
    p_record.add_argument("--source-commit", required=True)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command != "record-windows-evidence" and (
            (sys.platform == "win32" and any(_env_or_none(name) for name in ("SSH_CONNECTION", "SSH_CLIENT")))
            or any(_env_or_none(name) for name in ("WSL_DISTRO_NAME", "WSL_INTEROP"))
        ):
            raise OwnerError("Run this action on the Windows release machine, not through Windows SSH or WSL")
        exit_code = 0
        if args.command == "init":
            value = init_signing(
                args.profile,
                key_dir=args.key_dir,
                state_root=args.state_root,
                work_root=args.work_root,
            )
            if isinstance(value.get("distribution"), dict) and value["distribution"].get("ok") is False:
                exit_code = 2
        elif args.command == "build":
            value = build_installer(
                args.version,
                ref=args.ref,
                state_root=args.state_root,
                work_root=args.work_root,
                remote_root=args.remote_root,
                export_dir=args.export_dir,
                rebuild_from_sha256=args.rebuild_from_sha256,
            )
        elif args.command == "publish":
            with dist.temporary_registry_login():
                value = publish_release(
                    args.profile,
                    args.version,
                    approval=args.approval,
                    key_dir=args.key_dir,
                    state_root=args.state_root,
                    work_root=args.work_root,
                    remote_root=args.remote_root,
                )
        elif args.command == "refresh":
            value = refresh_metadata(
                args.profile,
                within_days=args.within_days,
                key_dir=args.key_dir,
                state_root=args.state_root,
                work_root=args.work_root,
            )
        elif args.command == "view":
            value = view_release_output(
                state_root=args.state_root,
                work_root=args.work_root,
                remote_root=args.remote_root,
            )
        elif args.command == "verify":
            value = verify_installer(args.package)
        elif args.command == "import-windows-evidence":
            value = import_windows_evidence(
                args.profile,
                args.version,
                args.report,
                state_root=args.state_root,
                work_root=args.work_root,
                remote_root=args.remote_root,
            )
        elif args.command == "accept-windows":
            value = accept_windows_installer(
                args.profile,
                args.version,
                state_root=args.state_root,
                work_root=args.work_root,
                remote_root=args.remote_root,
            )
        elif args.command == "record-windows-evidence":
            envelope_bytes = sys.stdin.buffer.read(16 * 1024 * 1024 + 1)
            value = _record_windows_evidence_remote(
                args.output_root,
                args.version,
                args.zip_sha256,
                args.source_commit,
                envelope_bytes,
            )
        else:  # pragma: no cover - argparse enforces choices
            raise OwnerError("Unsupported release-owner command")
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
        return exit_code
    except (OwnerError, ValueError, RuntimeError, OSError, KeyError, subprocess.SubprocessError) as exc:
        print(f"FactoriX release-owner: {_safe_error(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
