"""Assemble and validate exact offline ZIP payloads without following links."""
import hashlib
import json
import re
import shutil
import stat
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

from .manifest import dump
from .inventory import version_key
from .source import scan_stream

CHECKSUMS = "release/SHA256SUMS.txt"
REQUIRED = {
    "Setup-Windows.exe", "setup-windows.cmd", "setup-linux.sh", "bin/factorixctl-linux-amd64",
    "deployment/compose.yaml", "deployment/configuration.schema.json", "deployment/defaults.json",
    "deployment/clean-state-allowlist.json", "deployment/resource-policy.json", "deployment/retention-policy.json",
    "release/manifest.json", CHECKSUMS, "release/build-info.json", "images/factorix-images.tar.gz",
    "licenses/THIRD-PARTY-NOTICES.txt", "README.md", "README.html", "RELEASE-NOTES.md",
}


def digest_stream(stream) -> str:
    sha = hashlib.sha256()
    while data := stream.read(4 * 1024 * 1024):
        sha.update(data)
    return sha.hexdigest()


def digest(path: Path) -> str:
    with path.open("rb") as src:
        return digest_stream(src)


def assemble(source: Path, binaries: Path, root: Path, manifest: dict, info: dict, archive: Path) -> None:
    dist = source / "infrastructure/distribution"
    for folder in ("bin", "deployment", "release", "licenses", "images"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    for script in ("setup-linux.sh", "setup-windows.cmd"):
        shutil.copyfile(dist / "launchers" / script, root / script)
    shutil.copyfile(binaries / "factorixctl-linux-amd64", root / "bin/factorixctl-linux-amd64")
    shutil.copyfile(binaries / "Setup-Windows.exe", root / "Setup-Windows.exe")
    shutil.copyfile(dist / "compose.template.yaml", root / "deployment/compose.yaml")
    for name in ("configuration.schema.json", "defaults.json", "clean-state-allowlist.json", "resource-policy.json", "retention-policy.json"):
        shutil.copyfile(dist / name, root / "deployment" / name)
    shutil.copyfile(dist / "templates/THIRD-PARTY-NOTICES.txt", root / "licenses/THIRD-PARTY-NOTICES.txt")
    for name in ("README.md", "README.html", "RELEASE-NOTES.md"):
        text = (dist / "templates" / name).read_text(encoding="utf-8")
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
            mode = 0o755 if rel in {"setup-linux.sh", "bin/factorixctl-linux-amd64"} else 0o644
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


def verify(path: Path) -> dict:
    with ZipFile(path) as archive:
        root, paths = _entries(archive)
        if paths[CHECKSUMS].file_size > 65536:
            raise ValueError("Checksum manifest exceeds maximum size")
        sums = {}
        for line in archive.read(paths[CHECKSUMS]).decode("utf-8").splitlines():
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
        manifest = json.loads(archive.read(paths["release/manifest.json"]))
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or set(manifest.get("images", {})) != {"app", "postgres", "rabbitmq", "tdengine"}:
        raise ValueError("Unsupported release manifest")
    version = version_key(manifest.get("version", ""))
    if root != f"FactoriX-{version}" or not re.fullmatch(r"[0-9a-f]{40}", manifest.get("source_commit", "")):
        raise ValueError("Release manifest identity does not match package")
    adjacent = path.with_suffix(path.suffix + ".sha256")
    if adjacent.is_file() and adjacent.read_text(encoding="ascii").strip() != f"{digest(path)}  {path.name}":
        raise ValueError("External ZIP checksum mismatch")
    return manifest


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
            if rel in {"setup-linux.sh", "bin/factorixctl-linux-amd64"}:
                target.chmod(0o755)
    return package
