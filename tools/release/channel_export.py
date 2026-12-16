"""Metadata-only local export for a future GitHub Pages publication workflow.

Exports verified, unmodified small signed TUF metadata and target documents into a fresh
private directory. It never copies an installer ZIP, reads registry credentials, deploys
Pages, signs metadata or authorizes an update/apply operation.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import sys
from typing import Any

from . import channel as ch
from . import channel_client, channel_publish
from .channel_store import StaticRepositoryStore, StoreError, target_storage_relpath


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _link_or_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        if os.name == "nt" and sys.platform == "win32":
            info = path.lstat()
            return bool(getattr(info, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False
    return False


def _reject_symlinks(path: Path, description: str) -> None:
    candidate = path.absolute()
    for item in (candidate, *candidate.parents):
        if _link_or_reparse(item):
            raise channel_publish.PublicationError(f"{description} must not contain symlinks or reparse points")


def _root_signature(root: Any, signed_bytes: bytes, signatures: Any, message: str) -> None:
    try:
        root.verify_delegate(ch.Root.type, signed_bytes, signatures)
    except Exception as exc:
        raise channel_publish.PublicationError(f"{message}: {exc}") from exc


def _verify_root_history(store: StaticRepositoryStore, channel: str, current_version: int) -> list[tuple[str, bytes]]:
    if isinstance(current_version, bool) or not isinstance(current_version, int) or not (1 <= current_version <= 32):
        raise channel_publish.PublicationError("Root metadata version exceeds the export bound")
    files: list[tuple[str, bytes]] = []
    previous = None
    previous_bytes: bytes | None = None
    for version in range(1, current_version + 1):
        name = f"{version}.root.json"
        data = store.read_versioned_metadata(channel, "root", version, max_bytes=ch.MAX_METADATA_BYTES)
        if data is None:
            raise channel_publish.PublicationError(f"Root metadata history is missing {name}")
        try:
            metadata = ch.Metadata.from_bytes(data)
        except Exception as exc:
            raise channel_publish.PublicationError(f"Root metadata history is malformed at {name}") from exc
        if not isinstance(metadata.signed, ch.Root) or metadata.signed.version != version:
            raise channel_publish.PublicationError(f"Root metadata history has a wrong role or version at {name}")
        if metadata.signed.consistent_snapshot is not True:
            raise channel_publish.PublicationError("Root metadata history does not enable consistent snapshots")
        if previous is not None and previous_bytes is not None:
            _root_signature(previous, metadata.signed_bytes, metadata.signatures, f"Root {version} does not meet the previous root threshold")
        _root_signature(metadata.signed, metadata.signed_bytes, metadata.signatures, f"Root {version} does not meet its own threshold")
        files.append((name, data))
        previous, previous_bytes = metadata.signed, data
    current = store.read_metadata(channel, "root", max_bytes=ch.MAX_METADATA_BYTES)
    if current is None or previous_bytes is None or current != previous_bytes:
        raise channel_publish.PublicationError("Current root metadata does not match the versioned root history")
    files.append(("root.json", current))
    return files


def _fetch_target(store: StaticRepositoryStore, channel: str, logical: str, descriptor: Any) -> bytes:
    if descriptor is None:
        raise channel_publish.PublicationError(f"Signed target descriptor is missing: {logical}")
    sha = descriptor.hashes.get("sha256") if isinstance(getattr(descriptor, "hashes", None), dict) else None
    length = getattr(descriptor, "length", None)
    if not isinstance(sha, str) or not ch.SHA256_RE.fullmatch(sha) or type(length) is not int or length <= 0 or length > ch.MAX_METADATA_BYTES:
        raise channel_publish.PublicationError("Signed target descriptor has an invalid size or hash")
    try:
        data = store.read_target_bytes(channel, logical, sha, max_bytes=ch.MAX_METADATA_BYTES)
    except StoreError as exc:
        raise channel_publish.PublicationError(f"Signed target could not be read safely: {logical}") from exc
    if data is None or len(data) != length or _digest(data) != sha:
        raise channel_publish.PublicationError("Signed target bytes do not match their descriptor")
    return data


def export_pages(repository: Path, channel: str, pinned_root: Path, output: Path) -> dict[str, Any]:
    """Export one current coherent signed metadata bundle into a new private directory."""
    channel = ch.require_writable_channel(channel)
    source = Path(repository)
    _reject_symlinks(source, "Signed TUF source repository path")
    if not source.exists() or not source.is_dir():
        raise channel_publish.PublicationError("Signed TUF source repository must be an existing real directory")
    source_resolved = source.resolve()
    root_path = Path(pinned_root)
    _reject_symlinks(root_path, "Pinned public root path")
    if not root_path.is_file():
        raise channel_publish.PublicationError("Pinned public root file does not exist")
    parent = Path(output).parent
    _reject_symlinks(parent, "Export output parent path")
    if not parent.exists() or not parent.is_dir():
        raise channel_publish.PublicationError("Export output parent must be an existing real directory")
    output_abs = parent.resolve() / Path(output).name
    if Path(output).name in {"", ".", ".."} or os.path.lexists(output_abs):
        raise channel_publish.PublicationError("Export output must be a brand-new path")
    if output_abs == source_resolved or source_resolved in output_abs.parents or output_abs in source_resolved.parents:
        raise channel_publish.PublicationError("Export output must be separate from the signed source repository")

    store = StaticRepositoryStore(source)
    initial_chain = (store.read_metadata_sha256(channel, "root"), store.read_metadata_sha256(channel, "timestamp"))
    if None in initial_chain:
        raise channel_publish.PublicationError("Source signed metadata is incomplete")
    try:
        inspected = channel_client.inspect_channel(store, channel, root_path)
    except Exception as exc:
        raise channel_publish.PublicationError(f"Source signed metadata did not verify: {exc}") from exc
    if inspected.get("channel") != channel:
        raise channel_publish.PublicationError("Source signed metadata channel mismatch")
    try:
        state = channel_publish._verify_state_chain(store, channel, require_root=True)
    except Exception as exc:
        raise channel_publish.PublicationError(f"Source signed metadata state did not verify: {exc}") from exc
    if state is None or state.pointer is None or state.pointer_target is None:
        raise channel_publish.PublicationError("Source signed channel has no active or withdrawn pointer")
    if tuple(state.versions.values()) != tuple(inspected["metadata_versions"][role] for role in ("root", "targets", "snapshot", "timestamp")):
        raise channel_publish.PublicationError("Source signed metadata versions changed during verification")
    if state.pointer != inspected.get("pointer"):
        raise channel_publish.PublicationError("Source signed pointer changed during verification")
    if store.read_metadata_sha256(channel, "root") != initial_chain[0] or store.read_metadata_sha256(channel, "timestamp") != initial_chain[1]:
        raise channel_publish.PublicationError("Source signed metadata changed during export")

    pointer_path = ch.pointer_target_path(channel)
    action = state.pointer.get("action")
    if action not in {"publish", "promote", "withdraw"}:
        raise channel_publish.PublicationError("Source pointer action is unsupported")
    if action == "withdraw":
        allowed_paths = {pointer_path}
        targets_to_copy = [(pointer_path, state.pointer_target)]
    else:
        if action not in {"publish", "promote"}:
            raise channel_publish.PublicationError("Source pointer action is unsupported")
        if not isinstance(state.release, dict) or state.release.get("schema_version") != 2 or not isinstance(state.release.get("remote_oci"), dict):
            raise channel_publish.PublicationError("Pages export requires an active schema 2 release with verified remote OCI metadata")
        if state.package_provenance is None:
            raise channel_publish.PublicationError("Pages export requires the signed package provenance target")
        version = state.pointer.get("version")
        platform = state.pointer.get("platform")
        artifact = state.release.get("artifact")
        if not isinstance(version, str) or not isinstance(platform, str) or not isinstance(artifact, dict) or not isinstance(artifact.get("name"), str):
            raise channel_publish.PublicationError("Source release metadata is incomplete")
        release_path = ch.release_target_path(version, platform)
        provenance_path = ch.package_provenance_target_path(version, platform)
        artifact_path = ch.artifact_target_path(version, platform, artifact["name"])
        allowed_paths = {pointer_path, release_path, provenance_path, artifact_path}
        descriptor_map = {str(name): descriptor for name, descriptor in state.targets_md.signed.targets.items()}
        if set(descriptor_map) != allowed_paths:
            raise channel_publish.PublicationError("Signed targets metadata contains paths outside the metadata-only export allowlist")
        targets_to_copy = [
            (pointer_path, state.pointer_target),
            (release_path, state.release_target),
            (provenance_path, descriptor_map[provenance_path]),
        ]
    signed_paths = {str(name) for name in state.targets_md.signed.targets.keys()}
    if signed_paths != allowed_paths:
        raise channel_publish.PublicationError("Signed targets metadata does not match the metadata-only export allowlist")

    root_files = _verify_root_history(store, channel, state.versions["root"])
    targets_bytes = store.read_versioned_metadata(channel, "targets", state.versions["targets"], max_bytes=ch.MAX_METADATA_BYTES)
    snapshot_bytes = store.read_versioned_metadata(channel, "snapshot", state.versions["snapshot"], max_bytes=ch.MAX_METADATA_BYTES)
    timestamp_bytes = store.read_metadata(channel, "timestamp", max_bytes=ch.MAX_METADATA_BYTES)
    if targets_bytes is None or snapshot_bytes is None or timestamp_bytes is None:
        raise channel_publish.PublicationError("Source signed metadata is incomplete")
    if _digest(timestamp_bytes) != initial_chain[1] or _digest(root_files[-1][1]) != initial_chain[0]:
        raise channel_publish.PublicationError("Source signed metadata changed while reading metadata files")
    target_blobs = [(logical, _fetch_target(store, channel, logical, descriptor)) for logical, descriptor in targets_to_copy]
    if (store.read_metadata_sha256(channel, "root"), store.read_metadata_sha256(channel, "timestamp")) != initial_chain:
        raise channel_publish.PublicationError("Source signed metadata changed while reading targets")

    try:
        if os.name == "nt" and sys.platform == "win32":
            from . import windows_channel_store

            try:
                windows_channel_store.create_owner_only_directory(output_abs)
            except FileExistsError as exc:
                raise channel_publish.PublicationError("Export output could not be created exclusively") from exc
            except windows_channel_store.windows_key_acl.WindowsKeyPolicyError as exc:
                raise channel_publish.PublicationError(f"Export output could not be created safely: {exc}") from exc
        else:
            os.mkdir(output_abs, 0o700)
    except channel_publish.PublicationError:
        raise
    except OSError as exc:
        raise channel_publish.PublicationError("Export output could not be created exclusively") from exc
    exported: list[dict[str, Any]] = []
    try:
        out_store = StaticRepositoryStore(output_abs / "ota")
        for logical, blob in target_blobs:
            sha = _digest(blob)
            rel = target_storage_relpath(logical, sha)
            out_store.put_immutable_bytes(channel, rel, blob)
            exported.append({"path": f"ota/{channel}/{rel}", "length": len(blob), "sha256": sha})
        for name, data in root_files:
            if name == "root.json":
                continue
            rel = f"metadata/{name}"
            out_store.put_immutable_bytes(channel, rel, data)
            exported.append({"path": f"ota/{channel}/{rel}", "length": len(data), "sha256": _digest(data)})
        # Keep the current root pointer and versioned metadata exact; timestamp is written last.
        current_root = root_files[-1][1]
        out_store.put_immutable_bytes(channel, "metadata/root.json", current_root)
        exported.append({"path": f"ota/{channel}/metadata/root.json", "length": len(current_root), "sha256": _digest(current_root)})
        for rel, data in (
            (f"metadata/{state.versions['targets']}.targets.json", targets_bytes),
            (f"metadata/{state.versions['snapshot']}.snapshot.json", snapshot_bytes),
        ):
            out_store.put_immutable_bytes(channel, rel, data)
            exported.append({"path": f"ota/{channel}/{rel}", "length": len(data), "sha256": _digest(data)})
        out_store.put_immutable_bytes(channel, "metadata/timestamp.json", timestamp_bytes)
        exported.append({"path": f"ota/{channel}/metadata/timestamp.json", "length": len(timestamp_bytes), "sha256": _digest(timestamp_bytes)})
        try:
            out_inspected = channel_client.inspect_channel(
                StaticRepositoryStore(output_abs / "ota"), channel, root_path
            )
        except Exception as exc:
            raise channel_publish.PublicationError(f"Exported metadata did not independently verify: {exc}") from exc
        for key in ("verified", "channel", "action", "sequence", "version", "withdrawn_version", "platform", "source_commit", "artifact", "oci", "remote_oci", "compatibility", "release_target", "artifact_target", "release_metadata_sha256", "metadata_versions", "pointer", "release"):
            if out_inspected.get(key) != inspected.get(key):
                raise channel_publish.PublicationError(f"Exported metadata differs from the verified source at {key}")
        final_root_sha = store.read_metadata_sha256(channel, "root")
        final_timestamp_sha = store.read_metadata_sha256(channel, "timestamp")
        if (final_root_sha, final_timestamp_sha) != initial_chain:
            raise channel_publish.PublicationError("Source signed metadata changed during export")
        return {
            "status": "exported",
            "channel": channel,
            "action": action,
            "sequence": inspected["sequence"],
            "version": inspected["version"],
            "metadata_versions": dict(inspected["metadata_versions"]),
            "output": str(output_abs),
            "artifact_copied": False,
            "files": sorted(exported, key=lambda item: item["path"]),
        }
    except Exception:
        shutil.rmtree(output_abs, ignore_errors=True)
        raise
