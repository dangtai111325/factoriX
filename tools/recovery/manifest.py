"""Manifest schema, canonicalization and validation."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .errors import ManifestError
from .fsutil import validate_relative_path

MANIFEST_SCHEMA = "factorix.recovery.manifest/1"
ARCHIVE_VERSION = 1
CIPHER_NAME = "aes-256-gcm"
COMPONENT_KEYS = ("postgres", "tdengine", "rmq", "spool", "config_identity")
STATUSES = frozenset({"BACKED_UP", "NOT_APPLICABLE"})
_BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_TOP = {
    "schema",
    "backup_id",
    "created_at",
    "format",
    "source",
    "components",
    "files",
    "cutoff",
    "restore",
    "truthful_limitations",
}

TRUTHFUL_LIMITATIONS = [
    "Archive confidentiality/integrity is AES-256-GCM with caller-supplied key material. "
    "No transparent database encryption (TDE), HSM key custody or offsite replication is claimed or implemented.",
    "Key custody is external to this tool. Losing the key/passphrase makes the archive unrecoverable; "
    "leaking it compromises archive confidentiality. Keep key files 0600 in a 0700 directory, offline or separately protected.",
    "PostgreSQL backup is a logical custom-format pg_dump snapshot, not physical WAL/PITR; consistent cutoff "
    "depends on the maintenance barrier protocol quiescing writers during the dump.",
    "Cluster-global PostgreSQL roles/passwords are not dumped by pg_dump; restore requires the referenced owner "
    "roles to already exist in the fresh target cluster (post-restore verification checks role/owner fingerprints).",
    "TDengine and RabbitMQ components are explicit NOT_APPLICABLE entries in this slice; they are not silently omitted.",
]

_KEY_CUSTODY_PHRASE = "key custody"
_NO_TDE_PHRASE = "no transparent database encryption"


def canonical_json_bytes(obj: Any) -> bytes:
    """Deterministic UTF-8 JSON bytes for hashing and AAD binding."""
    try:
        text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"manifest is not canonicalizable JSON: {type(exc).__name__}") from None
    return text.encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_components(components: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Ensure all five component entries exist; missing ones become explicit NOT_APPLICABLE."""
    out: dict[str, dict[str, Any]] = {}
    for key in COMPONENT_KEYS:
        entry = components.get(key)
        if entry is None:
            out[key] = {
                "status": "NOT_APPLICABLE",
                "reason": "component not supplied to this backup run (explicit NOT_APPLICABLE, not omitted)",
                "files": [],
            }
            continue
        if not isinstance(entry, dict):
            raise ManifestError(f"component {key} must be an object")
        normalized = dict(entry)
        normalized.setdefault("files", [])
        if "status" not in normalized:
            raise ManifestError(f"component {key} missing status")
        out[key] = normalized
    extra = set(components) - set(COMPONENT_KEYS)
    if extra:
        raise ManifestError(f"unknown component keys: {sorted(extra)}")
    return out


def make_manifest(
    *,
    backup_id: str,
    created_at: str,
    format_info: dict[str, Any],
    source: dict[str, Any],
    components: dict[str, Any],
    files: list[dict[str, Any]],
    cutoff: dict[str, Any],
    restore: dict[str, Any],
    truthful_limitations: list[str] | None = None,
) -> dict[str, Any]:
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "backup_id": backup_id,
        "created_at": created_at,
        "format": dict(format_info),
        "source": dict(source),
        "components": normalize_components(components),
        "files": [dict(item) for item in files],
        "cutoff": dict(cutoff),
        "restore": dict(restore),
        "truthful_limitations": list(TRUTHFUL_LIMITATIONS if truthful_limitations is None else truthful_limitations),
    }
    validate_manifest(manifest)
    return manifest


def _require_str(value: Any, label: str, *, max_len: int = 4096) -> str:
    if not isinstance(value, str) or not value or len(value) > max_len:
        raise ManifestError(f"{label} must be a non-empty bounded string")
    if "\x00" in value:
        raise ManifestError(f"{label} contains a NUL byte")
    return value


def _validate_component(key: str, entry: Any, manifest_files: list[dict[str, Any]]) -> None:
    if not isinstance(entry, dict):
        raise ManifestError(f"component {key} must be an object")
    status = entry.get("status")
    if status not in STATUSES:
        raise ManifestError(f"component {key} has invalid status")
    files = entry.get("files", [])
    if not isinstance(files, list) or any(not isinstance(p, str) for p in files):
        raise ManifestError(f"component {key}.files must be a list of paths")
    for p in files:
        validate_relative_path(p, label=f"component {key} file")
    if status == "NOT_APPLICABLE":
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ManifestError(f"component {key} is NOT_APPLICABLE without an explicit reason")
        if files:
            raise ManifestError(f"component {key} is NOT_APPLICABLE but lists files")
    else:
        if not files:
            raise ManifestError(f"component {key} is BACKED_UP but lists no files")
        expected = sorted(f["path"] for f in manifest_files if f["component"] == key)
        if sorted(files) != expected:
            raise ManifestError(f"component {key}.files does not match manifest file entries")
    if "reason" in entry and entry["reason"] is not None and not isinstance(entry["reason"], str):
        raise ManifestError(f"component {key}.reason must be a string or null")
    if "verification" in entry and not isinstance(entry["verification"], (dict, type(None))):
        raise ManifestError(f"component {key}.verification must be an object or null")


def validate_manifest(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ManifestError("manifest must be a JSON object")
    missing = _REQUIRED_TOP - set(manifest)
    if missing:
        raise ManifestError(f"manifest missing required fields: {sorted(missing)}")
    extra = set(manifest) - _REQUIRED_TOP
    if extra:
        raise ManifestError(f"manifest has unexpected fields: {sorted(extra)}")
    if manifest["schema"] != MANIFEST_SCHEMA:
        raise ManifestError("unsupported manifest schema")
    backup_id = manifest["backup_id"]
    if not isinstance(backup_id, str) or not _BACKUP_ID_RE.match(backup_id):
        raise ManifestError("manifest backup_id is invalid")
    _require_str(manifest["created_at"], "manifest.created_at", max_len=64)

    fmt = manifest["format"]
    if not isinstance(fmt, dict):
        raise ManifestError("manifest.format must be an object")
    if fmt.get("archive_version") != ARCHIVE_VERSION:
        raise ManifestError("manifest archive_version mismatch")
    if fmt.get("cipher") != CIPHER_NAME:
        raise ManifestError("manifest cipher mismatch")
    if fmt.get("manifest_location") != "trailer":
        raise ManifestError("manifest_location must be 'trailer'")
    if not isinstance(fmt.get("chunk_size"), int) or isinstance(fmt.get("chunk_size"), bool) or fmt["chunk_size"] <= 0:
        raise ManifestError("manifest chunk_size is invalid")
    _require_str(fmt.get("key_custody"), "manifest.format.key_custody", max_len=512)

    source = manifest["source"]
    if not isinstance(source, dict):
        raise ManifestError("manifest.source must be an object")
    if not isinstance(source.get("targets"), dict):
        raise ManifestError("manifest.source.targets must be an object")

    components = manifest["components"]
    if not isinstance(components, dict) or set(components) != set(COMPONENT_KEYS):
        raise ManifestError(f"manifest.components must contain exactly {list(COMPONENT_KEYS)}")

    files = manifest["files"]
    if not isinstance(files, list):
        raise ManifestError("manifest.files must be a list")
    seen_paths: set[str] = set()
    for index, item in enumerate(files):
        if not isinstance(item, dict) or set(item) != {"path", "component", "size", "sha256"}:
            raise ManifestError(f"manifest file entry {index} has invalid fields")
        path = validate_relative_path(item["path"], label=f"manifest file entry {index} path")
        if path in seen_paths:
            raise ManifestError(f"duplicate manifest file path: {path}")
        seen_paths.add(path)
        if item["component"] not in COMPONENT_KEYS:
            raise ManifestError(f"manifest file entry {index} has unknown component")
        if not isinstance(item["size"], int) or isinstance(item["size"], bool) or item["size"] < 0:
            raise ManifestError(f"manifest file entry {index} has invalid size")
        if not isinstance(item["sha256"], str) or not _SHA256_RE.match(item["sha256"]):
            raise ManifestError(f"manifest file entry {index} has invalid sha256")
        if item["path"].startswith("/") or ".." in item["path"].split("/"):
            raise ManifestError("unsafe manifest file path")

    for key in COMPONENT_KEYS:
        _validate_component(key, components[key], files)

    if not isinstance(manifest["cutoff"], dict):
        raise ManifestError("manifest.cutoff must be an object")

    restore = manifest["restore"]
    if not isinstance(restore, dict):
        raise ManifestError("manifest.restore must be an object")
    compat = restore.get("compatibility")
    if not isinstance(compat, dict):
        raise ManifestError("manifest.restore.compatibility must be an object")
    if compat.get("min_archive_version") != ARCHIVE_VERSION:
        raise ManifestError("manifest restore min_archive_version mismatch")
    if compat.get("fresh_target_required") is not True:
        raise ManifestError("manifest must declare fresh_target_required=true")
    if compat.get("clean_supported") is not False:
        raise ManifestError("manifest must declare clean_supported=false")

    limits = manifest["truthful_limitations"]
    if not isinstance(limits, list) or not limits or any(not isinstance(x, str) or not x for x in limits):
        raise ManifestError("manifest.truthful_limitations must be a non-empty list of strings")
    joined = " ".join(limits).lower()
    if _KEY_CUSTODY_PHRASE not in joined:
        raise ManifestError("manifest must document key custody limitation")
    if _NO_TDE_PHRASE not in joined:
        raise ManifestError("manifest must explicitly disclaim TDE/offsite claims")
    return manifest
