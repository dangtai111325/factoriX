"""Read-only python-tuf client verification for static channels."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import tempfile
from typing import Any

from . import channel as ch
from .channel_store import StaticRepositoryStore, StoreError

try:
    from tuf.api import exceptions as tuf_exceptions
    from tuf.ngclient import Updater
    from tuf.ngclient.fetcher import FetcherInterface

    _CLIENT_IMPORT_ERROR: Exception | None = None
except ImportError as exc:  # pragma: no cover
    tuf_exceptions = None  # type: ignore[assignment]
    Updater = object  # type: ignore[assignment]
    FetcherInterface = object  # type: ignore[assignment]
    _CLIENT_IMPORT_ERROR = exc

_FetcherBase = FetcherInterface if _CLIENT_IMPORT_ERROR is None else object
_LOCAL_PREFIX = "local://repository/"


class LocalRepositoryFetcher(_FetcherBase):
    """python-tuf FetcherInterface backed by the local owner-only static repository."""

    def __init__(self, store: StaticRepositoryStore, channel: str):
        ch.require_tuf()
        self.store = store
        self.channel = channel

    def _fetch(self, url: str):
        ch.require_tuf()
        if not isinstance(url, str) or not url.startswith(_LOCAL_PREFIX):
            raise tuf_exceptions.DownloadError("Unsupported repository URL")
        rel = url[len(_LOCAL_PREFIX):]
        try:
            fd = self.store.open_channel_file(self.channel, rel)
        except FileNotFoundError:
            raise tuf_exceptions.DownloadHTTPError(f"Repository object not found: {rel}", 404) from None
        except StoreError as exc:
            raise tuf_exceptions.DownloadError(str(exc)) from exc

        def chunks():
            with os.fdopen(fd, "rb") as stream:
                while chunk := stream.read(65536):
                    yield chunk

        return chunks()


def _as_store(repository: Path | StaticRepositoryStore) -> StaticRepositoryStore:
    if isinstance(repository, StaticRepositoryStore):
        return repository
    return StaticRepositoryStore(Path(repository))


def _read_bounded_file(path: Path, *, max_bytes: int, label: str) -> bytes:
    if path.is_symlink():
        raise ch.MetadataError(f"{label} must not be a symlink")
    try:
        info = path.lstat()
    except OSError as exc:
        raise ch.MetadataError(f"Unable to inspect {label}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ch.MetadataError(f"{label} is not a regular file")
    if info.st_size <= 0 or info.st_size > max_bytes:
        raise ch.MetadataError(f"{label} is empty or exceeds its size bound")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(max_bytes + 1)
        if not data or len(data) > max_bytes:
            raise ch.MetadataError(f"{label} is empty or exceeds its size bound")
        return data
    finally:
        if fd >= 0:
            os.close(fd)


def _read_cached_version(metadata_dir: Path, filename: str) -> int | None:
    try:
        data = (metadata_dir / filename).read_bytes()
        md = ch.Metadata.from_bytes(data)
        return int(md.signed.version)
    except Exception:
        return None


def _load_verified_channel(
    repository: Path | StaticRepositoryStore,
    channel: str,
    pinned_root: Path,
    *,
    expected_version: str | None = None,
    expected_platform: str | None = None,
    expected_artifact_sha256: str | None = None,
    expected_oci_digest: str | None = None,
    verify_artifact: bool = True,
) -> dict[str, Any]:
    ch.require_tuf()
    channel = ch.validate_read_channel(channel)
    if expected_platform is not None and expected_platform not in ch.PLATFORMS:
        raise ch.PolicyError(f"Unsupported platform: {expected_platform!r}")
    if expected_artifact_sha256 is not None and not ch.SHA256_RE.fullmatch(expected_artifact_sha256):
        raise ch.PolicyError("expected artifact SHA-256 is invalid")
    if expected_oci_digest is not None and not ch.OCI_DIGEST_RE.fullmatch(expected_oci_digest):
        raise ch.PolicyError("expected OCI digest is invalid")
    store = _as_store(repository)
    if not store.channel_exists(channel):
        raise ch.RepositoryStateError(f"TUF repository is not initialized for channel {channel!r}")
    pinned_bytes = _read_bounded_file(Path(pinned_root), max_bytes=ch.MAX_METADATA_BYTES, label="pinned root metadata")
    try:
        root_md = ch.Metadata.from_bytes(pinned_bytes)
        if not isinstance(root_md.signed, ch.Root):
            raise ch.RepositoryStateError("Pinned root metadata is not a TUF root")
    except ch.RepositoryStateError:
        raise
    except Exception as exc:
        raise ch.RepositoryStateError(f"Invalid pinned root metadata: {exc}") from exc

    with tempfile.TemporaryDirectory(prefix=f"factorix-tuf-verify-{channel}-") as tmp:
        work = Path(tmp)
        metadata_dir = work / "metadata"
        target_dir = work / "targets"
        metadata_dir.mkdir(mode=0o700)
        target_dir.mkdir(mode=0o700)
        updater = ch.Updater(
            metadata_dir=str(metadata_dir),
            metadata_base_url=f"{_LOCAL_PREFIX}metadata/",
            target_dir=str(target_dir),
            target_base_url=f"{_LOCAL_PREFIX}targets/",
            fetcher=LocalRepositoryFetcher(store, channel),
            bootstrap=pinned_bytes,
        )
        try:
            updater.refresh()
        except Exception as exc:
            raise ch.RepositoryStateError(f"TUF refresh verification failed: {exc}") from exc

        pointer_path = ch.pointer_target_path(channel)
        pointer_info = updater.get_targetinfo(pointer_path)
        if pointer_info is None:
            raise ch.RepositoryStateError("Channel has no published pointer target")
        pointer_file = target_dir / "channel-pointer.json"
        try:
            updater.download_target(pointer_info, str(pointer_file))
        except Exception as exc:
            raise ch.RepositoryStateError(f"TUF pointer target verification failed: {exc}") from exc
        pointer_bytes = _read_bounded_file(pointer_file, max_bytes=ch.MAX_METADATA_BYTES, label="channel pointer")
        pointer = ch.validate_pointer(
            ch.parse_json_strict(pointer_bytes),
            expected_channel=channel,
            expected_version=expected_version,
            expected_platform=expected_platform,
        )

        metadata_versions = {
            "root": _read_cached_version(metadata_dir, "root.json"),
            "targets": _read_cached_version(metadata_dir, "targets.json"),
            "snapshot": _read_cached_version(metadata_dir, "snapshot.json"),
            "timestamp": _read_cached_version(metadata_dir, "timestamp.json"),
        }
        base_result: dict[str, Any] = {
            "verified": True,
            "channel": channel,
            "action": pointer["action"],
            "sequence": pointer["sequence"],
            "version": pointer["version"] if pointer["action"] != "withdraw" else pointer["withdrawn_version"],
            "withdrawn_version": pointer["withdrawn_version"],
            "pointer_target": pointer_path,
            "pointer": pointer,
            "metadata_versions": metadata_versions,
            "root_version": metadata_versions["root"],
            "targets_version": metadata_versions["targets"],
            "snapshot_version": metadata_versions["snapshot"],
            "timestamp_version": metadata_versions["timestamp"],
        }
        if pointer["action"] == "withdraw":
            if expected_artifact_sha256 is not None or expected_oci_digest is not None:
                raise ch.MetadataError("Channel is withdrawn; no active artifact or OCI digest")
            base_result.update(
                {
                    "platform": None,
                    "source_commit": None,
                    "artifact": None,
                    "oci": None,
                    "remote_oci": None,
                    "compatibility": None,
                    "release_target": None,
                    "artifact_target": None,
                    "release_metadata_sha256": None,
                    "artifact_verified": False,
                    "release": None,
                }
            )
            return base_result

        release_path = pointer["release_target"]
        expected_release_path = ch.release_target_path(pointer["version"], pointer["platform"])
        if release_path != expected_release_path:
            raise ch.MetadataError("Channel pointer references an unexpected release metadata path")
        release_info = updater.get_targetinfo(release_path)
        if release_info is None:
            raise ch.RepositoryStateError("Channel pointer references missing release metadata target")
        release_file = target_dir / "release-metadata.json"
        try:
            updater.download_target(release_info, str(release_file))
        except Exception as exc:
            raise ch.RepositoryStateError(f"TUF release metadata verification failed: {exc}") from exc
        release_bytes = _read_bounded_file(release_file, max_bytes=ch.MAX_METADATA_BYTES, label="release metadata")
        release = ch.validate_release_metadata(
            ch.parse_json_strict(release_bytes),
            expected_version=pointer["version"],
            expected_platform=pointer["platform"],
            expected_source_commit=pointer["source_commit"],
            expected_artifact_sha256=expected_artifact_sha256,
            expected_oci_digest=expected_oci_digest,
            expected_channel=channel,
        )
        if (
            pointer["artifact"] != release["artifact"]
            or pointer["oci"] != release["oci"]
            or pointer["compatibility"] != release["compatibility"]
            or hashlib.sha256(release_bytes).hexdigest() != pointer["release_metadata_sha256"]
        ):
            raise ch.MetadataError("Channel pointer does not match its bound release metadata")
        artifact_path = ch.artifact_target_path(release["version"], release["platform"], release["artifact"]["name"])
        artifact_info = updater.get_targetinfo(artifact_path)
        if artifact_info is None:
            raise ch.RepositoryStateError("Channel pointer references missing artifact target")
        if artifact_info.length != release["artifact"]["length"] or artifact_info.hashes.get("sha256") != release["artifact"]["sha256"]:
            raise ch.MetadataError("Artifact target does not match release metadata")
        artifact_verified = False
        if verify_artifact:
            artifact_file = target_dir / "artifact.zip"
            try:
                updater.download_target(artifact_info, str(artifact_file))
            except Exception as exc:
                raise ch.RepositoryStateError(f"TUF artifact verification failed: {exc}") from exc
            artifact_verified = True

        base_result.update(
            {
                "platform": pointer["platform"],
                "source_commit": pointer["source_commit"],
                "artifact": release["artifact"],
                "oci": release["oci"],
                "remote_oci": release.get("remote_oci"),
                "compatibility": release["compatibility"],
                "release_target": release_path,
                "artifact_target": artifact_path,
                "release_metadata_sha256": pointer["release_metadata_sha256"],
                "artifact_verified": artifact_verified,
                "release": release,
            }
        )
        return base_result


def verify_channel(
    repository: Path | StaticRepositoryStore,
    channel: str,
    pinned_root: Path,
    *,
    expected_version: str | None = None,
    expected_platform: str | None = None,
    expected_artifact_sha256: str | None = None,
    expected_oci_digest: str | None = None,
    verify_artifact: bool = True,
) -> dict[str, Any]:
    """Read-only TUF client verification (timestamp -> snapshot -> targets -> pointer/release/artifact)."""
    return _load_verified_channel(
        repository,
        channel,
        pinned_root,
        expected_version=expected_version,
        expected_platform=expected_platform,
        expected_artifact_sha256=expected_artifact_sha256,
        expected_oci_digest=expected_oci_digest,
        verify_artifact=verify_artifact,
    )


def inspect_channel(
    repository: Path | StaticRepositoryStore,
    channel: str,
    pinned_root: Path,
    *,
    expected_version: str | None = None,
    expected_platform: str | None = None,
) -> dict[str, Any]:
    """Read-only TUF client inspection; verifies metadata/targets but does not download the artifact."""
    return _load_verified_channel(
        repository,
        channel,
        pinned_root,
        expected_version=expected_version,
        expected_platform=expected_platform,
        verify_artifact=False,
    )
