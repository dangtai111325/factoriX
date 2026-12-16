"""Read-only registry proof for FactoriX app OCI metadata.

This module measures the exact manifest and config bytes from a fixed, channel-scoped
registry through the external ``regctl`` client and validates their identity against
an already verified local qualified ZIP. It never uploads, pulls layers, accepts
credentials, changes registry configuration, or enables an installation update.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import threading
from typing import Any

from . import channel as ch

REGCTL_TIMEOUT_S = 60
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_CONFIG_BYTES = 4 * 1024 * 1024
MAX_LAYERS = 1024

OCI_IMAGE_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
DOCKER_IMAGE_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
MANIFEST_TYPES = frozenset({OCI_IMAGE_MANIFEST, DOCKER_IMAGE_MANIFEST})
CONFIG_TYPES = frozenset({
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json",
})
LAYER_TYPES = frozenset({
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.oci.image.layer.v1.tar+zstd",
    "application/vnd.docker.image.rootfs.diff.tar",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
})


class RegistryProofError(RuntimeError):
    """The exact registry identity could not be measured or did not match."""


def _digest(value: Any, name: str) -> str:
    if not isinstance(value, str) or not ch.OCI_DIGEST_RE.fullmatch(value):
        raise RegistryProofError(f"Invalid {name}")
    return value


def _positive_int(value: Any, name: str, maximum: int) -> int:
    if type(value) is not int or not (1 <= value <= maximum):
        raise RegistryProofError(f"Invalid {name}")
    return value


def _annotations(value: Any) -> None:
    if not isinstance(value, dict) or len(value) > 64:
        raise RegistryProofError("Invalid OCI annotations")
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str) or len(key) > 256 or len(item) > 1024:
            raise RegistryProofError("Invalid OCI annotations")


def _descriptor(value: Any, name: str, *, media_types: frozenset[str], maximum: int) -> tuple[str, str, int]:
    if not isinstance(value, dict):
        raise RegistryProofError(f"{name} must be an object")
    allowed = {"mediaType", "digest", "size", "annotations"}
    if not {"mediaType", "digest", "size"}.issubset(value) or not set(value).issubset(allowed):
        raise RegistryProofError(f"{name} descriptor has unexpected or missing fields")
    media_type = value["mediaType"]
    if not isinstance(media_type, str) or media_type not in media_types:
        raise RegistryProofError(f"Unsupported {name} media type")
    digest = _digest(value["digest"], f"{name}.digest")
    size = _positive_int(value["size"], f"{name}.size", maximum)
    if "annotations" in value:
        _annotations(value["annotations"])
    return media_type, digest, size


def _read_bounded(args: list[str], *, maximum: int, label: str) -> bytes:
    """Read exact stdout bytes from regctl with no shell, stderr capture or unbounded buffering."""
    executable = shutil.which("regctl")
    if executable is None:
        raise RegistryProofError(
            "regctl is required for registry proof; install and authenticate an approved regctl client first"
        )
    try:
        process = subprocess.Popen(
            [executable, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError as exc:
        raise RegistryProofError(f"Unable to start regctl for {label}") from exc
    chunks: list[bytes] = []
    total = 0
    overflow = threading.Event()

    def drain() -> None:
        nonlocal total
        stdout = process.stdout
        if stdout is None:
            return
        try:
            while True:
                chunk = stdout.read(min(64 * 1024, maximum + 1 - total))
                if not chunk:
                    return
                chunks.append(chunk)
                total += len(chunk)
                if total > maximum:
                    overflow.set()
                    process.kill()
                    return
        finally:
            stdout.close()

    reader = threading.Thread(target=drain, name="regctl-stdout", daemon=True)
    reader.start()
    try:
        try:
            returncode = process.wait(timeout=REGCTL_TIMEOUT_S)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait()
            raise RegistryProofError(f"regctl timed out reading {label}") from exc
        reader.join(timeout=2)
        if reader.is_alive():
            process.kill()
            process.wait()
            raise RegistryProofError(f"regctl did not finish reading {label}")
        if overflow.is_set() or total > maximum:
            raise RegistryProofError(f"Registry {label} exceeds its size bound")
        if returncode != 0:
            raise RegistryProofError(f"regctl failed reading {label}")
        return b"".join(chunks)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _parse_document(raw: bytes, *, maximum: int, label: str) -> dict[str, Any]:
    try:
        value = ch.parse_json_strict(raw, max_bytes=maximum)
    except ch.MetadataError as exc:
        raise RegistryProofError(f"Malformed registry {label}: {exc}") from exc
    if not isinstance(value, dict):
        raise RegistryProofError(f"Registry {label} must be a JSON object")
    return value


def verify_remote_oci(
    channel: str,
    manifest_digest: str,
    *,
    version: str,
    source_commit: str,
    expected_config: str,
) -> dict[str, Any]:
    """Verify exact fixed-repo manifest/config bytes and return strict remote_oci metadata."""
    repository = ch.REMOTE_REPOSITORY_BY_CHANNEL.get(channel)
    if repository is None:
        raise RegistryProofError("Unsupported channel for remote OCI")
    manifest_digest = _digest(manifest_digest, "remote manifest digest")
    expected_config = _digest(expected_config, "local OCI config identity")
    manifest_args = [
        "manifest",
        "get",
        f"{repository}@{manifest_digest}",
        "--format",
        "raw-body",
    ]
    manifest_raw = _read_bounded(manifest_args, maximum=MAX_MANIFEST_BYTES, label="manifest")
    manifest_length = len(manifest_raw)
    if manifest_length == 0 or manifest_length > MAX_MANIFEST_BYTES:
        raise RegistryProofError("Registry manifest exceeds its size bound")
    if hashlib.sha256(manifest_raw).hexdigest() != manifest_digest.removeprefix("sha256:"):
        raise RegistryProofError("Registry manifest bytes do not match the requested digest")
    manifest = _parse_document(manifest_raw, maximum=MAX_MANIFEST_BYTES, label="manifest")
    allowed_top = {"schemaVersion", "mediaType", "config", "layers", "annotations"}
    if not {"schemaVersion", "mediaType", "config", "layers"}.issubset(manifest) or not set(manifest).issubset(allowed_top):
        raise RegistryProofError("Unsupported registry manifest fields")
    if type(manifest["schemaVersion"]) is not int or manifest["schemaVersion"] != 2:
        raise RegistryProofError("Unsupported registry manifest schema")
    if not isinstance(manifest["mediaType"], str) or manifest["mediaType"] not in MANIFEST_TYPES:
        raise RegistryProofError("Unsupported registry manifest media type")
    if "annotations" in manifest:
        _annotations(manifest["annotations"])
    _, config_digest, config_size = _descriptor(
        manifest["config"], "config", media_types=CONFIG_TYPES, maximum=MAX_CONFIG_BYTES
    )
    if config_digest != expected_config:
        raise RegistryProofError("Registry manifest config digest differs from the qualified ZIP config")
    layers = manifest["layers"]
    if not isinstance(layers, list) or not (1 <= len(layers) <= MAX_LAYERS):
        raise RegistryProofError("Registry manifest must describe bounded runtime layers")
    for index, layer in enumerate(layers):
        _descriptor(layer, f"layer[{index}]", media_types=LAYER_TYPES, maximum=ch.MAX_ARTIFACT_BYTES)

    config_raw = _read_bounded(
        ["blob", "get", repository, config_digest],
        maximum=MAX_CONFIG_BYTES,
        label="config blob",
    )
    if len(config_raw) != config_size:
        raise RegistryProofError("Registry config size does not match its manifest descriptor")
    if hashlib.sha256(config_raw).hexdigest() != config_digest.removeprefix("sha256:"):
        raise RegistryProofError("Registry config bytes do not match the pinned config digest")
    config = _parse_document(config_raw, maximum=MAX_CONFIG_BYTES, label="config blob")
    if config.get("os") != "linux" or config.get("architecture") != "amd64":
        raise RegistryProofError("Registry config is not linux/amd64")
    rootfs = config.get("rootfs")
    if not isinstance(rootfs, dict) or rootfs.get("type") != "layers":
        raise RegistryProofError("Registry config rootfs type is unsupported")
    diff_ids = rootfs.get("diff_ids")
    if not isinstance(diff_ids, list) or len(diff_ids) != len(layers):
        raise RegistryProofError("Registry config diff_ids do not match runtime layers")
    for diff_id in diff_ids:
        _digest(diff_id, "rootfs.diff_ids")
    runtime = config.get("config")
    if not isinstance(runtime, dict):
        raise RegistryProofError("Registry config runtime labels are missing")
    if "Labels" in runtime and "labels" in runtime and runtime["Labels"] != runtime["labels"]:
        raise RegistryProofError("Registry config labels are ambiguous")
    labels = runtime.get("Labels", runtime.get("labels"))
    if not isinstance(labels, dict):
        raise RegistryProofError("Registry config labels are missing")
    expected_labels = {
        "com.factorix.product": "FactoriX",
        "org.opencontainers.image.version": version,
        "org.opencontainers.image.revision": source_commit,
    }
    for key, expected in expected_labels.items():
        if labels.get(key) != expected:
            raise RegistryProofError(f"Registry config label {key} does not match the qualified release")
    result = {
        "repository": repository,
        "platform": "linux/amd64",
        "manifest_digest": manifest_digest,
        "config_identity": config_digest,
        "manifest_length": manifest_length,
    }
    try:
        return ch.validate_remote_oci(result)
    except ch.MetadataError as exc:
        raise RegistryProofError(f"Invalid registry remote OCI identity: {exc}") from exc
