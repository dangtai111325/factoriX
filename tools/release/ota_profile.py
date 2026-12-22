"""Select one pinned OTA channel in the temporary Git archive before building launchers."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

# Rotation must update the pinned public metadata and its audited digest together.
ROOT_SHA256 = {
    "internal": "be4bda97af9233aad888dd09144a007bc6c4fa12be8e04caf010818b032004de",
    "staging": "6f9433cd42b88eaec3099213119feeccfc3378c693238582e3339ba1bac237df",
}


def checked_root(path: Path, channel: str) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024:
        raise ValueError("Missing or unsafe OTA public root")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != ROOT_SHA256.get(channel):
        raise ValueError("OTA public root does not match the selected channel")
    expires = datetime.fromisoformat(json.loads(data)["signed"]["expires"].replace("Z", "+00:00"))
    if expires <= datetime.now(timezone.utc):
        raise ValueError("Embedded OTA public root expired. Review the signed root history.")
    return data


def prepare_archive(source: Path, version: str, *, staging_root: Path | None = None) -> str:
    """A test key can only be supplied for a private prerelease, never the public ZIP."""
    bootstrap = source / "apps/bootstrap/src"
    channel_file = bootstrap / "ota-channel.txt"
    root = bootstrap / "ota-trust-root.json"
    if channel_file.read_text(encoding="ascii").strip() != "internal":
        raise ValueError("The committed release channel must be internal")
    checked_root(root, "internal")
    if staging_root is None:
        return "internal"
    if "-" not in version:
        raise ValueError("The staging channel requires a prerelease version")
    data = checked_root(staging_root, "staging")
    root.write_bytes(data)
    channel_file.write_text("staging\n", encoding="ascii")
    return "staging"
