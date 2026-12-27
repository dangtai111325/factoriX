"""Assemble and validate exact offline ZIP payloads without following links."""
from dataclasses import dataclass
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

from .manifest import dump
from .inventory import version_key
from .source import scan_stream

CHECKSUMS = "release/SHA256SUMS.txt"
EXECUTABLES = {"setup-linux.sh", "bin/factorixctl-linux-amd64"}
REQUIRED = {
    "Setup-Windows.exe", "setup-windows.cmd", "setup-linux.sh", "bin/factorixctl-linux-amd64",
    "deployment/compose.yaml", "deployment/configuration.schema.json", "deployment/defaults.json",
    "deployment/clean-state-allowlist.json", "deployment/resource-policy.json", "deployment/retention-policy.json",
    "release/manifest.json", CHECKSUMS, "release/build-info.json", "images/factorix-images.tar.gz",
    "licenses/THIRD-PARTY-NOTICES.txt", "README.md", "README.html", "RELEASE-NOTES.md",
}


def _valid_alias(alias) -> bool:
    if not isinstance(alias, str) or not 1 <= len(alias) <= 255 or "@" in alias:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in alias):
        return False
    repository, separator, tag = alias.rpartition(":")
    if not separator or not 1 <= len(repository) <= 200 or repository.startswith("/") or repository.endswith("/") or "//" in repository:
        return False
    if not re.fullmatch(r"[a-z0-9._/-]+", repository):
        return False
    return bool(1 <= len(tag) <= 128 and not tag.startswith("-") and re.fullmatch(r"[A-Za-z0-9._-]+", tag))


def _validate_v2_images(images) -> None:
    services = {"app", "postgres", "rabbitmq", "tdengine"}
    if not isinstance(images, dict) or set(images) != services:
        raise ValueError("Online manifest must describe exactly four scoped images")
    aliases, configs, manifests = set(), set(), set()
    digest = re.compile(r"sha256:[0-9a-f]{64}")
    for service in sorted(services):
        entry = images[service]
        if not isinstance(entry, dict) or set(entry) != {"alias", "image_id", "manifest_digest"}:
            raise ValueError(f"Online manifest has an unexpected image shape for {service}")
        alias, config, manifest_digest = entry["alias"], entry["image_id"], entry["manifest_digest"]
        if not _valid_alias(alias):
            raise ValueError(f"Online manifest has an invalid alias for {service}")
        if not isinstance(config, str) or not isinstance(manifest_digest, str) or not digest.fullmatch(config) or not digest.fullmatch(manifest_digest):
            raise ValueError(f"Online manifest lacks valid dual digests for {service}")
        if alias in aliases or config in configs or manifest_digest in manifests:
            raise ValueError("Online manifest repeats an image identity")
        aliases.add(alias); configs.add(config); manifests.add(manifest_digest)


def digest_stream(stream) -> str:
    sha = hashlib.sha256()
    while data := stream.read(4 * 1024 * 1024):
        sha.update(data)
    return sha.hexdigest()


def digest(path: Path) -> str:
    with path.open("rb") as src:
        return digest_stream(src)


def render_compose(template: str, *, ota: bool) -> str:
    """Omit only the marked OTA mount, environment and secret blocks in installer-only media."""
    output = []
    inside = False
    blocks = 0
    for line in template.splitlines(keepends=True):
        marker = line.strip()
        if marker == "# OTA-BEGIN" and not inside:
            inside = True
        elif marker == "# OTA-END" and inside:
            inside = False
            blocks += 1
        elif marker in {"# OTA-BEGIN", "# OTA-END"}:
            raise ValueError("Unpaired OTA delimiter in the Compose template")
        elif ota or not inside:
            output.append(line)
    if inside or blocks != 4:
        raise ValueError("Expected four OTA blocks in the Compose template")
    rendered = "".join(output)
    if not ota and ("update-secret" in rendered or "FACTORIX_UPDATE_" in rendered):
        raise ValueError("Unexpected OTA declaration outside the marked Compose blocks")
    return rendered


def assemble(source: Path, binaries: Path, root: Path, manifest: dict, info: dict, archive: Path) -> None:
    dist = source / "infrastructure/distribution"
    for folder in ("bin", "deployment", "release", "licenses", "images"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    for script in ("setup-linux.sh", "setup-windows.cmd"):
        shutil.copyfile(dist / "launchers" / script, root / script)
    shutil.copyfile(binaries / "factorixctl-linux-amd64", root / "bin/factorixctl-linux-amd64")
    shutil.copyfile(binaries / "Setup-Windows.exe", root / "Setup-Windows.exe")
    compose = (dist / "compose.template.yaml").read_text(encoding="utf-8")
    ota = manifest.get("capabilities", {}).get("ota") is True
    (root / "deployment/compose.yaml").write_text(render_compose(compose, ota=ota), encoding="utf-8", newline="\n")
    for name in ("configuration.schema.json", "defaults.json", "clean-state-allowlist.json", "resource-policy.json", "retention-policy.json"):
        shutil.copyfile(dist / name, root / "deployment" / name)
    schema = manifest.get("schema_version")
    if type(schema) is not int or schema not in (1, 2):
        raise ValueError("Unsupported release manifest schema")
    templates = dist / "templates" / ("online" if schema == 2 else "")
    shutil.copyfile(templates / "THIRD-PARTY-NOTICES.txt", root / "licenses/THIRD-PARTY-NOTICES.txt")
    for name in ("README.md", "README.html", "RELEASE-NOTES.md"):
        text = (templates / name).read_text(encoding="utf-8")
        guidance = (
            "In Administration → Software Updates, an administrator can check for signed application "
            "updates and approve a restart. Use Check for updates on each installation. Review the version, then select Install update and Confirm downtime and install. Reload the console after reconnection. Only a compatible release with the same database schema can be applied. Before repeated upgrades, refresh older host Agents from the matching signed installer as described in the wiki. Keep the host Update Agent running. Plan for a short "
            "interruption to collection and the web interface. Storage services are not replaced."
            if ota else "This package does not include an Update Agent. Use the installer for a new installation."
        )
        if ota and manifest["version"] == "1.0.0":
            guidance += (
                " This is the first OTA-enabled 1.0.0 installer. Earlier 1.0.0 media cannot update "
                "to this build through Software Updates or Repair. Check the ZIP checksum and source "
                "revision. Back up existing data before installing into a new managed location."
            )
        text = text.replace("@UPDATE_GUIDANCE@", guidance)
        (root / name).write_text(text.replace("@VERSION@", manifest["version"]).replace("@COMMIT@", manifest["source_commit"]), encoding="utf-8")
    dump(root / "release/manifest.json", manifest)
    dump(root / "release/build-info.json", info)
    archive.rename(root / "images/factorix-images.tar.gz")
    lines = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            if rel not in {"Setup-Windows.exe", "bin/factorixctl-linux-amd64", "images/factorix-images.tar.gz"}:
                with path.open("rb") as src:
                    scan_stream(src, rel)
            lines.append(f"{digest(path)}  {rel}\n")
    (root / CHECKSUMS).write_text("".join(lines), encoding="utf-8", newline="\n")


def make_zip(root: Path, target: Path) -> Path:
    with ZipFile(target, "x", compression=ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(root).as_posix()
            arcname = f"{root.name}/{rel}"
            entry = ZipInfo(arcname)
            entry.create_system = 3
            mode = 0o755 if rel in EXECUTABLES else 0o644
            entry.external_attr = (stat.S_IFREG | mode) << 16
            entry.compress_type = ZIP_STORED if rel.endswith(".gz") else ZIP_DEFLATED
            with path.open("rb") as src, archive.open(entry, "w", force_zip64=True) as dst:
                shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
    checksum = target.with_suffix(target.suffix + ".sha256")
    with checksum.open("x", encoding="ascii", newline="\n") as out:
        out.write(f"{digest(target)}  {target.name}\n")
    return checksum


def _entries(archive: ZipFile) -> tuple[str, dict]:
    roots, paths, lowered = set(), {}, set()
    for item in archive.infolist():
        name = item.filename
        pp = PurePosixPath(name)
        parts = name.split("/")
        if (len(parts) < 2 or pp.is_absolute() or "\\" in name or ":" in name or "\x00" in item.orig_filename
                or any(x in {".", "..", ""} for x in parts)
                or any(x.rstrip(" .") != x for x in parts)
                or stat.S_IFMT(item.external_attr >> 16) not in {0, stat.S_IFREG}):
            raise ValueError(f"Unsafe ZIP entry: {name!r}")
        roots.add(parts[0]); rel = "/".join(parts[1:]); key = name.casefold()
        if key in lowered:
            raise ValueError("Duplicate archive path")
        cap = 16 * 1024**3 if rel == "images/factorix-images.tar.gz" else 64 * 1024**2
        if item.file_size > cap:
            raise ValueError(f"ZIP entry exceeds its payload limit: {rel!r}")
        lowered.add(key); paths[rel] = item
    if len(roots) != 1 or paths.keys() != REQUIRED:
        raise ValueError("ZIP does not match the exact FactoriX payload inventory")
    return roots.pop(), paths


@dataclass(frozen=True)
class VerifiedZipIdentity:
    manifest: dict
    manifest_sha256: str
    package_fingerprint: str
    compose_sha256: str
    zip_sha256: str
    zip_length: int


def _verify_zip(stream) -> tuple[dict, str, str, str]:
    with ZipFile(stream) as archive:
        root, paths = _entries(archive)
        if paths[CHECKSUMS].file_size > 65536:
            raise ValueError("Checksum manifest exceeds maximum size")
        checksums_raw = archive.read(paths[CHECKSUMS])
        try:
            checksums_text = checksums_raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Checksum manifest is not UTF-8") from exc
        package_fingerprint = hashlib.sha256(checksums_raw).hexdigest()
        sums = {}
        for line in checksums_text.splitlines():
            match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
            if not match or match[2] in sums:
                raise ValueError("Malformed package checksum list")
            sums[match[2]] = match[1]
        if sums.keys() != paths.keys() - {CHECKSUMS}:
            raise ValueError("Checksum list is incomplete or references unknown package paths")
        for rel, expected in sums.items():
            with archive.open(paths[rel]) as stream:
                if digest_stream(stream) != expected:
                    raise ValueError(f"Package checksum mismatch for {rel}")
        if paths["release/manifest.json"].file_size > 65536:
            raise ValueError("Release manifest exceeds maximum size")
        manifest_raw = archive.read(paths["release/manifest.json"])
        manifest_sha256 = hashlib.sha256(manifest_raw).hexdigest()
        if manifest_sha256 != sums["release/manifest.json"]:
            raise ValueError("Package checksum mismatch for release/manifest.json")
        manifest = json.loads(manifest_raw)
        compose_sha256 = sums["deployment/compose.yaml"]
    if not isinstance(manifest, dict):
        raise ValueError("Unsupported release manifest")
    schema = manifest.get("schema_version")
    if type(schema) is not int or schema not in (1, 2) or not isinstance(manifest.get("images"), dict) or set(manifest["images"]) != {"app", "postgres", "rabbitmq", "tdengine"}:
        raise ValueError("Unsupported release manifest")
    if schema == 2:
        _validate_v2_images(manifest["images"])
    version = version_key(manifest.get("version", ""))
    if root != f"FactoriX-{version}" or not re.fullmatch(r"[0-9a-f]{40}", manifest.get("source_commit", "")):
        raise ValueError("Release manifest identity does not match package")
    return manifest, manifest_sha256, package_fingerprint, compose_sha256


def verify(path: Path) -> dict:
    with path.open("rb") as stream:
        manifest, _, _, _ = _verify_zip(stream)
    adjacent = path.with_suffix(path.suffix + ".sha256")
    if adjacent.is_file() and adjacent.read_text(encoding="ascii").strip() != f"{digest(path)}  {path.name}":
        raise ValueError("External ZIP checksum mismatch")
    return manifest


def _zip_stat_signature(info: os.stat_result) -> tuple:
    return (
        getattr(info, "st_dev", 0),
        getattr(info, "st_ino", 0),
        getattr(info, "st_size", 0),
        getattr(info, "st_mtime_ns", None),
        # NTFS path and handle queries can give different meanings to ctime on
        # Python 3.12+. Compare creation times across APIs and ctime within each API.
        getattr(info, "st_birthtime_ns", None) if os.name == "nt" else info.st_ctime_ns,
    )


def _digest_open_stream_bounded(stream, max_bytes: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    while chunk := stream.read(4 * 1024 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("Offline ZIP exceeds its size bound while reading")
        digest.update(chunk)
    return digest.hexdigest(), total


def verify_qualified_zip(path: Path, *, max_bytes: int) -> VerifiedZipIdentity:
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError("Invalid offline ZIP size bound")
    try:
        before = os.lstat(path)
    except OSError as exc:
        raise ValueError("Unable to stat exact offline ZIP") from exc
    if stat.S_ISLNK(before.st_mode):
        raise ValueError("Offline ZIP must not be a symlink")
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Offline ZIP is not a regular file")
    if before.st_size <= 0 or before.st_size > max_bytes:
        raise ValueError("Offline ZIP is empty or exceeds its size bound")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("Unable to open exact offline ZIP safely") from exc
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("Offline ZIP is not a regular file")
        if opened.st_size <= 0 or opened.st_size > max_bytes:
            raise ValueError("Offline ZIP is empty or exceeds its size bound")
        if _zip_stat_signature(before) != _zip_stat_signature(opened):
            raise ValueError("Offline ZIP changed before it was opened")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            manifest, manifest_sha256, package_fingerprint, compose_sha256 = _verify_zip(stream)
            try:
                stream.seek(0)
            except OSError as exc:
                raise ValueError("Unable to rewind exact offline ZIP") from exc
            zip_sha256, zip_length = _digest_open_stream_bounded(stream, max_bytes)
            after = os.fstat(stream.fileno())
        path_after = os.lstat(path)
        if (
            _zip_stat_signature(opened) != _zip_stat_signature(after)
            or _zip_stat_signature(opened) != _zip_stat_signature(path_after)
            or opened.st_ctime_ns != after.st_ctime_ns
            or before.st_ctime_ns != path_after.st_ctime_ns
        ):
            raise ValueError("Offline ZIP changed while it was being verified")
        if zip_length != opened.st_size:
            raise ValueError("Offline ZIP length differs from verified file size")
        return VerifiedZipIdentity(
            manifest=manifest,
            manifest_sha256=manifest_sha256,
            package_fingerprint=package_fingerprint,
            compose_sha256=compose_sha256,
            zip_sha256=zip_sha256,
            zip_length=zip_length,
        )
    finally:
        if fd >= 0:
            os.close(fd)


def extract(path: Path, dest: Path) -> Path:
    verify(path)
    destination = dest.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with ZipFile(path) as archive:
        root, paths = _entries(archive)
        if sum(i.file_size for i in paths.values()) > shutil.disk_usage(destination).free:
            raise ValueError("Insufficient capacity to extract ZIP safely")
        package = destination / root
        package.mkdir(mode=0o700, exist_ok=False)
        for rel, entry in paths.items():
            target = package.joinpath(*PurePosixPath(rel).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
            # Match the verified payload modes regardless of the extracting user’s umask.
            target.chmod(0o755 if rel in EXECUTABLES else 0o644)
    return package
