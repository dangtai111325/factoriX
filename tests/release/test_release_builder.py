"""X-001 / I-010 / retention: the offline release pipeline refuses unsafe or partial output.

The suite drives the real ``tools.release`` APIs against temporary directories. It
never runs ``docker buildx``, ``docker image save`` or ``docker compose``, so no image,
container, volume or installation state changes. The package fixture is assembled the
way ``packaging.assemble`` assembles it: same payload inventory, same checksum list.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import types
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import builder, cli, images, inventory, manifest, packaging, retention, source  # noqa: E402

VERSION = "0.1.0-demo.1"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
EXECUTABLES = {"setup-linux.sh", "bin/factorixctl-linux-amd64"}
SERVICES = ("postgres", "rabbitmq", "tdengine")
# Assembled at import time so this test file never carries a contiguous canary or key header
# that a release scan of the repository would (correctly) reject.
CANARY = b"FACTORIX_RELEASE_SECRET_" + b"CANARY_RELEASE1"
PRIVATE_KEY_HEADER = b"-----BEGIN " + b"RSA PRIVATE KEY-----"


def fixture_manifest(version: str = VERSION, commit: str = COMMIT, *, profile: str = "offline") -> dict:
    image_specs = {
        service: {"alias": f"factorix-deps/{service}:{version}", "image_id": "sha256:" + hashlib.sha256(service.encode()).hexdigest()}
        for service in SERVICES
    }
    image_specs["app"] = {"alias": f"factorix/appliance:{version}", "image_id": "sha256:" + hashlib.sha256(b"app").hexdigest()}
    if profile == "online":
        for service in [*SERVICES, "app"]:
            image_specs[service]["manifest_digest"] = "sha256:" + hashlib.sha256(f"manifest-{service}".encode()).hexdigest()
    return manifest.make_manifest(ROOT, version, commit, image_specs, packaging=profile)


def payload_files() -> dict[str, bytes]:
    return {
        "Setup-Windows.exe": b"MZ fixture",
        "setup-windows.cmd": b"@echo off\r\n",
        "setup-linux.sh": b"#!/usr/bin/env bash\nexit 0\n",
        "bin/factorixctl-linux-amd64": b"\x7fELF fixture",
        "deployment/compose.yaml": b"services: {}\n",
        "deployment/configuration.schema.json": b'{"schema_version": 1}\n',
        "deployment/defaults.json": b'{"policy_version": 1}\n',
        "deployment/clean-state-allowlist.json": b'{"schema_version": 1}\n',
        "deployment/resource-policy.json": b'{"schema_version": 1}\n',
        "deployment/retention-policy.json": b'{"schema_version": 1}\n',
        "release/build-info.json": b'{"schema_version": 1}\n',
        "images/factorix-images.tar.gz": b"\x1f\x8b fixture",
        "licenses/THIRD-PARTY-NOTICES.txt": b"notices\n",
        "README.md": b"readme\n",
        "README.html": b"<html></html>\n",
        "RELEASE-NOTES.md": b"notes\n",
    }


def bundle(parent: Path, version: str = VERSION, commit: str = COMMIT, *, profile: str = "offline") -> tuple[Path, dict]:
    """Assemble a payload that matches the documented package inventory."""
    meta = fixture_manifest(version, commit, profile=profile)
    root = parent / f"FactoriX-{version}"
    root.mkdir(parents=True)
    files = payload_files()
    assert set(files) | {"release/manifest.json", packaging.CHECKSUMS} == packaging.REQUIRED
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    manifest.dump(root / "release/manifest.json", meta)
    lines = sorted(
        f"{packaging.digest(path)}  {path.relative_to(root).as_posix()}\n" for path in root.rglob("*") if path.is_file()
    )
    (root / packaging.CHECKSUMS).write_text("".join(lines), encoding="utf-8")
    return root, meta


def package(parent: Path, *, profile: str = "offline", **kwargs) -> tuple[Path, dict]:
    root, meta = bundle(parent, profile=profile, **kwargs)
    archive = parent / f"FactoriX-{kwargs.get('version', VERSION)}-linux-amd64-{profile}.zip"
    packaging.make_zip(root, archive)
    return archive, meta


def rezip(
    root: Path,
    target: Path,
    *,
    drop: tuple[str, ...] = (),
    replace: tuple[str, bytes] | None = None,
    extras: tuple[tuple[str, bytes, int], ...] = (),
) -> Path:
    """Rewrite the payload with one deliberate defect, mimicking ``make_zip``."""
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(root).as_posix()
            if rel in drop:
                continue
            data = path.read_bytes()
            if replace is not None and rel == replace[0]:
                data = replace[1]
            info = zipfile.ZipInfo(f"{root.name}/{rel}")
            info.external_attr = (stat.S_IFREG | (0o755 if rel in EXECUTABLES else 0o644)) << 16
            archive.writestr(info, data)
        for name, data, kind in extras:
            info = zipfile.ZipInfo(name)
            info.external_attr = (kind | 0o644) << 16
            archive.writestr(info, data)
    return target


# --- X-001: package payload shape -------------------------------------------------


@pytest.mark.parametrize("mask", [0o002, 0o022, 0o077])
def test_verified_package_round_trips_and_extracts(tmp_path: Path, mask: int) -> None:
    archive, meta = package(tmp_path)
    assert packaging.verify(archive) == meta

    previous = os.umask(mask)
    try:
        written = packaging.extract(archive, tmp_path / "extract")
    finally:
        os.umask(previous)
    assert written == (tmp_path / "extract").resolve() / f"FactoriX-{VERSION}"
    for rel in payload_files():
        assert (written / rel).is_file(), rel
        expected_mode = 0o755 if rel in EXECUTABLES else 0o644
        assert (written / rel).stat().st_mode & 0o777 == expected_mode, rel
    assert written.stat().st_mode & 0o777 == 0o700

    with pytest.raises(FileExistsError):
        packaging.extract(archive, tmp_path / "extract")


@pytest.mark.parametrize(
    "name",
    [
        f"FactoriX-{VERSION}/../evil.txt",
        "../evil.txt",
        "/etc/passwd",
        f"FactoriX-{VERSION}/./evil.txt",
        f"FactoriX-{VERSION}/dir\\evil.txt",
        f"FactoriX-{VERSION}/drive:evil.txt",
    ],
)
def test_path_escape_entries_are_rejected(tmp_path: Path, name: str) -> None:
    root, _ = bundle(tmp_path)
    archive = rezip(root, tmp_path / "escape.zip", extras=((name, b"x", stat.S_IFREG),))
    with pytest.raises(ValueError, match="Unsafe ZIP entry"):
        packaging.verify(archive)


def test_symlink_and_special_entries_are_rejected(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    for kind, suffix in ((stat.S_IFLNK, "symlink"), (stat.S_IFDIR, "directory")):
        archive = rezip(root, tmp_path / f"{suffix}.zip", extras=((f"{root.name}/linked", b"/etc/shadow", kind),))
        with pytest.raises(ValueError, match="Unsafe ZIP entry"):
            packaging.verify(archive)


def test_duplicate_entries_are_rejected_including_case_folds(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    exact = rezip(root, tmp_path / "dup.zip", extras=((f"{root.name}/README.md", b"second copy", stat.S_IFREG),))
    with pytest.raises(ValueError, match="Duplicate archive path"):
        packaging.verify(exact)
    folded = rezip(root, tmp_path / "folded.zip", extras=((f"{root.name}/readme.md", b"second copy", stat.S_IFREG),))
    with pytest.raises(ValueError, match="Duplicate archive path"):
        packaging.verify(folded)


def test_incomplete_or_unexpected_payload_is_rejected(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    missing = rezip(root, tmp_path / "missing.zip", drop=("README.html",))
    with pytest.raises(ValueError, match="exact FactoriX payload inventory"):
        packaging.verify(missing)
    extra = rezip(root, tmp_path / "extra.zip", extras=((f"{root.name}/notes.txt", b"x", stat.S_IFREG),))
    with pytest.raises(ValueError, match="exact FactoriX payload inventory"):
        packaging.verify(extra)


def test_package_root_and_commit_must_match_the_manifest(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    renamed = root.rename(tmp_path / "FactoriX-9.9.9")
    archive = rezip(renamed, tmp_path / "renamed.zip")
    with pytest.raises(ValueError, match="identity does not match package"):
        packaging.verify(archive)

    other = tmp_path / "other"
    other.mkdir()
    root, _ = bundle(other, commit="not-a-sha")
    archive = rezip(root, tmp_path / "short.zip")
    with pytest.raises(ValueError, match="identity does not match package"):
        packaging.verify(archive)


# --- I-010: checksums -------------------------------------------------------------


def test_tampered_payload_fails_checksum_verification(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    tampered = rezip(root, tmp_path / "tampered.zip", replace=("README.md", b"readme\nswapped after signing\n"))
    with pytest.raises(ValueError, match="Package checksum mismatch for README.md"):
        packaging.verify(tampered)


def test_missing_checksum_manifest_is_rejected(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    archive = rezip(root, tmp_path / "no-sums.zip", drop=(packaging.CHECKSUMS,))
    with pytest.raises(ValueError, match="exact FactoriX payload inventory"):
        packaging.verify(archive)


def test_malformed_checksum_list_is_rejected(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    archive = rezip(root, tmp_path / "bad-sums.zip", replace=(packaging.CHECKSUMS, b"not a checksum line\n"))
    with pytest.raises(ValueError, match="Malformed package checksum list"):
        packaging.verify(archive)


def test_checksum_list_must_cover_the_payload_exactly(tmp_path: Path) -> None:
    root, _ = bundle(tmp_path)
    lines = (root / packaging.CHECKSUMS).read_text(encoding="utf-8").splitlines()
    pruned = "\n".join(line for line in lines if "README.html" not in line) + "\n"
    archive = rezip(root, tmp_path / "pruned.zip", replace=(packaging.CHECKSUMS, pruned.encode()))
    with pytest.raises(ValueError, match="Checksum list is incomplete"):
        packaging.verify(archive)


def test_external_zip_checksum_must_match(tmp_path: Path) -> None:
    archive, _ = package(tmp_path)
    sidecar = archive.with_suffix(archive.suffix + ".sha256")
    assert sidecar.is_file()
    sidecar.write_text(f"{'0' * 64}  {archive.name}\n", encoding="ascii")
    with pytest.raises(ValueError, match="External ZIP checksum mismatch"):
        packaging.verify(archive)


# --- promotion, retention and preservation ----------------------------------------


def candidate(parent: Path, name: str, marker: str) -> Path:
    path = parent / name
    path.mkdir()
    (path / "marker").write_text(marker, encoding="utf-8")
    return path


def test_promotion_moves_the_candidate_and_never_replaces_a_release(tmp_path: Path) -> None:
    root = tmp_path / "releases"
    root.mkdir()
    first = candidate(tmp_path, "first", "first build")
    target = inventory.promote(root, first, "1.0.0")
    assert target == root / "qualified" / "1.0.0"
    assert (target / "marker").read_text(encoding="utf-8") == "first build"
    assert not first.exists()

    second = candidate(tmp_path, "second", "second build")
    with pytest.raises(FileExistsError):
        inventory.promote(root, second, "1.0.0")
    assert second.is_dir(), "a refused promotion must leave the new candidate intact"
    assert (target / "marker").read_text(encoding="utf-8") == "first build"
    assert sorted(p.name for p in (root / "qualified").iterdir()) == ["1.0.0"]


@pytest.mark.parametrize("version", ["../1.0.0", "1.0", "v1.0.0", "1.0.0 ", "1.0.0-demo!", ""])
def test_promotion_rejects_unsafe_versions(tmp_path: Path, version: str) -> None:
    with pytest.raises(ValueError):
        inventory.promote(tmp_path / "releases", candidate(tmp_path, "build", "x"), version)


def test_promotion_rejects_links_and_missing_candidates(tmp_path: Path) -> None:
    root = tmp_path / "releases"
    real = candidate(tmp_path, "real", "x")
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="Invalid promotion directory"):
        inventory.promote(root, link, "1.0.0")
    with pytest.raises(ValueError, match="Invalid promotion directory"):
        inventory.promote(root, tmp_path / "absent", "1.0.0")

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root.mkdir()
    (root / "qualified").symlink_to(elsewhere)
    with pytest.raises(ValueError, match="Invalid promotion directory"):
        inventory.promote(root, real, "1.0.0")


def seeded_index(tmp_path: Path) -> Path:
    root = tmp_path / "releases"
    (root / "qualified").mkdir(parents=True)
    releases = {}
    for day in range(1, 6):
        version = f"1.0.{day}"
        (root / "qualified" / version).mkdir()
        releases[version] = {"state": "qualified", "qualified_at": f"2026-12-0{day}T00:00:00+00:00", "pinned": False}
    for version, entry in {
        "0.9.0": {"state": "qualified", "qualified_at": "2026-11-30T00:00:00+00:00", "pinned": True},
        "0.9.1": {"state": "qualified", "qualified_at": "2026-11-29T00:00:00+00:00", "distributed": True},
        "2.0.0": {"state": "candidate", "qualified_at": ""},
        "2.0.1": {"state": "failed"},
        "2.0.2": {"state": "expired", "qualified_at": "2026-01-01T00:00:00+00:00"},
    }.items():
        (root / "qualified" / version).mkdir()
        releases[version] = entry
    inventory.write_index(root, {"schema_version": 1, "releases": releases})
    return root


def test_retention_keeps_the_newest_releases_and_protects_pinned_ones(tmp_path: Path) -> None:
    root = seeded_index(tmp_path)
    assert sorted(p.name for p in retention.retention_candidates(root)) == ["1.0.1", "1.0.2"]
    assert sorted(p.name for p in retention.retention_candidates(root, limit=1)) == ["1.0.1", "1.0.2", "1.0.3", "1.0.4"]
    assert all(p.parent == root / "qualified" for p in retention.retention_candidates(root, limit=0))


def test_retention_skips_versions_without_a_directory(tmp_path: Path) -> None:
    root = seeded_index(tmp_path)
    (root / "qualified" / "1.0.1").rmdir()
    assert sorted(p.name for p in retention.retention_candidates(root)) == ["1.0.2"]


def test_retention_refuses_a_linked_qualified_directory(tmp_path: Path) -> None:
    root = tmp_path / "releases"
    root.mkdir()
    (root / "qualified").symlink_to(tmp_path)
    inventory.write_index(root, {"schema_version": 1, "releases": {}})
    with pytest.raises(ValueError, match="Unsafe qualified directory"):
        retention.retention_candidates(root)


def test_cleanup_dry_run_preserves_every_release(tmp_path: Path) -> None:
    from tools.release.cleanup import cleanup

    root = seeded_index(tmp_path)
    index_before = (root / "release-index.json").read_bytes()
    report = cleanup(root, dry_run=True)
    assert report["removed"] == []
    assert len(report["eligible"]) == 2
    assert (root / "release-index.json").read_bytes() == index_before
    assert (root / "qualified" / "1.0.1").is_dir()


def test_cleanup_only_removes_expired_candidates_and_keeps_pinned_releases(tmp_path: Path) -> None:
    from tools.release.cleanup import cleanup

    root = seeded_index(tmp_path)
    report = cleanup(root, dry_run=False)
    assert sorted(Path(path).name for path in report["removed"]) == ["1.0.1", "1.0.2"]
    assert sorted(p.name for p in (root / "qualified").iterdir()) == [
        "0.9.0", "0.9.1", "1.0.3", "1.0.4", "1.0.5", "2.0.0", "2.0.1", "2.0.2",
    ]
    index = inventory.read_index(root)
    assert index["releases"]["1.0.1"]["state"] == "expired"
    assert index["releases"]["1.0.5"]["state"] == "qualified"


def test_under_capacity_staging_refuses_before_writing_anything(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "releases"
    prior = root / "qualified" / "1.0.0"
    prior.mkdir(parents=True)
    (prior / "marker").write_text("previous release", encoding="utf-8")

    monkeypatch.setattr(builder, "shutil", types.SimpleNamespace(disk_usage=lambda _: types.SimpleNamespace(free=1024)))
    with pytest.raises(RuntimeError, match="existing services are protected"):
        builder.require_capacity(root)
    assert not (root / "staging").exists(), "a refused build must not create staging output"
    assert (prior / "marker").read_text(encoding="utf-8") == "previous release"

    monkeypatch.setattr(
        builder, "shutil", types.SimpleNamespace(disk_usage=lambda _: types.SimpleNamespace(free=64 * 1024**3))
    )
    builder.require_capacity(root)


# --- X-004: release inputs --------------------------------------------------------


def test_clean_release_input_passes_the_secret_scan(tmp_path: Path) -> None:
    tree = tmp_path / "source"
    (tree / "docs").mkdir(parents=True)
    (tree / ".env.example").write_text("FACTORIX_DATA_KEY=example-value\n", encoding="utf-8")
    (tree / "docs" / "readme.md").write_text("ordinary text\n", encoding="utf-8")
    source.scan_source(tree)


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("notes.txt", CANARY, "Sensitive content"),
        ("key.txt", PRIVATE_KEY_HEADER + b"\n", "Sensitive content"),
        (".env", b"FACTORIX_DATA_KEY=aaaaaaaaaaaaaaaaaaaaaaaa\n", "Sensitive file name"),
        ("installation.env", b"FX_INSTANCE_ID=1\n", "Sensitive file name"),
        ("id_rsa", b"key\n", "Sensitive file name"),
        ("prod.key", b"key\n", "Sensitive file name"),
        ("db.dump", b"dump\n", "Sensitive file name"),
        ("state.sqlite3", b"SQLite format 3\x00", "Sensitive file name"),
    ],
)
def test_release_input_scan_rejects_secrets_and_canaries(tmp_path: Path, name: str, content: bytes, message: str) -> None:
    tree = tmp_path / "source"
    tree.mkdir()
    (tree / name).write_bytes(content)
    with pytest.raises(ValueError, match=message):
        source.scan_source(tree)


def test_canary_split_across_a_read_boundary_is_still_detected(tmp_path: Path) -> None:
    tree = tmp_path / "source"
    tree.mkdir()
    header = PRIVATE_KEY_HEADER
    (tree / "payload.bin").write_bytes(b"a" * (1024 * 1024 - 10) + header)
    with pytest.raises(ValueError, match="Sensitive content"):
        source.scan_source(tree)


def test_release_input_scan_rejects_links_and_special_files(tmp_path: Path) -> None:
    tree = tmp_path / "source"
    (tree / "bin").mkdir(parents=True)
    (tree / "bin" / "real").write_bytes(b"binary\n")
    (tree / "bin" / "linked").symlink_to(tree / "bin" / "real")
    with pytest.raises(ValueError, match="not a regular file"):
        source.scan_source(tree)


# --- committed source gate --------------------------------------------------------


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=release@example.invalid", "-c", "user.name=Release Test", *args],
        cwd=cwd,
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


@pytest.fixture()
def git_repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git is unavailable")
    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "-q", cwd=repo)
    (repo / "app.py").write_text("print('x')\n", encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "initial", cwd=repo)
    return repo


def test_committed_source_archives_a_clean_revision(git_repo: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    sha = source.committed_source(git_repo, "HEAD", work / "source")
    assert len(sha) == 40 and sha == git("rev-parse", "HEAD", cwd=git_repo)
    assert (work / "source" / "app.py").is_file()
    assert not (work / "source.tar").exists(), "the temporary Git archive must not survive"
    assert (work / "source").stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(os.name == "nt", reason="POSIX archive input modes")
def test_committed_source_preserves_runtime_readability_under_private_umask(
    git_repo: Path, tmp_path: Path,
) -> None:
    scripts = git_repo / "scripts"
    scripts.mkdir()
    entry = scripts / "entry.sh"
    entry.write_text("#!/bin/sh\n", encoding="utf-8")
    entry.chmod(0o755)
    git("add", "-A", cwd=git_repo)
    git("commit", "-q", "-m", "tracked launcher", cwd=git_repo)
    dest = tmp_path / "source"
    previous = os.umask(0o077)
    try:
        source.committed_source(git_repo, "HEAD", dest)
    finally:
        os.umask(previous)
    assert dest.stat().st_mode & 0o777 == 0o700
    assert (dest / "app.py").stat().st_mode & 0o777 == 0o644
    assert (dest / "scripts").stat().st_mode & 0o777 == 0o755
    assert (dest / "scripts" / "entry.sh").stat().st_mode & 0o777 == 0o755


def test_committed_source_refuses_a_dirty_worktree(git_repo: Path, tmp_path: Path) -> None:
    (git_repo / "app.py").write_text("print('changed')\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError, match="clean Git worktree"):
        source.committed_source(git_repo, "HEAD", work / "source")
    assert not (work / "source").exists()


def test_committed_source_refuses_an_unresolvable_reference(git_repo: Path, tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(subprocess.CalledProcessError):
        source.committed_source(git_repo, "does-not-exist", work / "source")


def test_export_distinguishes_oci_manifest_and_config_identity(tmp_path):
    from hashlib import sha256
    import io
    import json
    import tarfile

    from tools.release.images import inspect_archive

    def encoded(value):
        return json.dumps(value, sort_keys=True).encode()

    def digest(value):
        return "sha256:" + sha256(value).hexdigest()

    def blob(identity):
        return "blobs/sha256/" + identity.split(":", 1)[1]

    config = encoded({"os": "linux", "architecture": "amd64"})
    config_id = digest(config)
    image_manifest = encoded({"config": {"digest": config_id}, "layers": []})
    manifest_id = digest(image_manifest)
    alias = "factorix-deps/fixture:test"
    fixture = tmp_path / "export.tar"
    with tarfile.open(fixture, "w") as archive:
        entries = {
            "manifest.json": encoded([{"Config": blob(config_id), "RepoTags": [alias], "Layers": []}]),
            "index.json": encoded({"manifests": [{"digest": manifest_id, "platform": {"os": "linux", "architecture": "amd64"}}]}),
            blob(config_id): config,
            blob(manifest_id): image_manifest,
        }
        for name, data in entries.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
    assert inspect_archive(fixture, {"app": {"alias": alias, "platform_identity": manifest_id}}) == {
        "app": {"alias": alias, "image_id": config_id, "manifest_digest": manifest_id}
    }
    with pytest.raises(ValueError, match="approved linux/amd64"):
        inspect_archive(fixture, {"app": {"alias": alias, "platform_identity": "sha256:" + "0" * 64}})


def test_image_format_labels_do_not_exempt_credentials():
    from io import BytesIO
    from tools.release.source import scan_stream

    label = b"-----BEGIN " + b"PRIVATE KEY-----"
    prefix = b"FOR1\0BEAM"
    sqlite = b"SQLite format " + b"3\x00"
    scan_stream(BytesIO(prefix + label), "opt/fixture.beam", image=True)
    scan_stream(BytesIO(prefix + sqlite), "opt/fixture.beam", image=True)
    with pytest.raises(ValueError):
        scan_stream(BytesIO(prefix + label + b"\n" + b"A" * 64), "opt/fixture.beam", image=True)
    with pytest.raises(ValueError):
        scan_stream(BytesIO(sqlite + b"unwanted data"), "opt/fixture", image=True)
    with pytest.raises(ValueError):
        scan_stream(BytesIO(label), "src/sensitive.txt")
    with pytest.raises(ValueError):
        scan_stream(BytesIO(prefix + b"FACTORIX_RELEASE_" + b"SECRET_CANARY_DONT_SHIP"), "usr/lib/libfixture.so", image=True)
    with pytest.raises(ValueError):
        scan_stream(BytesIO(b"unexpected"), "data/history", image=True)


@pytest.mark.parametrize("foreign", [False, True])
def test_locked_dependencies_accept_only_known_existing_aliases(monkeypatch, foreign):
    import json
    from pathlib import Path
    from tools.release import images

    lock = Path("infrastructure/distribution/image-lock.json")
    specs = json.loads(lock.read_text())["images"]
    sources = {r["source"]: r["image_id"] for r in specs.values()}
    platform_ids = {name: "sha256:" + str(i)*64 for i, name in enumerate(sources, 1)}
    aliases = {r["alias"]: platform_ids[r["source"]] for r in specs.values()}
    if foreign:
        aliases[specs["postgres"]["alias"]] = "sha256:" + "f"*64
    monkeypatch.setattr(images, "inspect", lambda src: {"Id": sources[src]})
    monkeypatch.setattr(images, "image_id", aliases.get)

    def docker(*args, capture=False):
        assert args[:2] == ("image", "inspect") and capture
        return platform_ids[args[-1]]

    monkeypatch.setattr(images, "docker", docker)
    if foreign:
        with pytest.raises(ValueError, match="Refusing to overwrite"):
            images.locked_images(lock)
    else:
        assert all(not entry["temporary_alias"] for entry in images.locked_images(lock).values())



def _rewrite_manifest(root: Path, meta: dict) -> None:
    manifest.dump(root / "release/manifest.json", meta)
    lines = sorted(
        f"{packaging.digest(path)}  {path.relative_to(root).as_posix()}\n"
        for path in root.rglob("*") if path.is_file() and path.name != "SHA256SUMS.txt"
    )
    (root / packaging.CHECKSUMS).write_text("".join(lines), encoding="utf-8")


def test_online_profile_pins_default_and_exact_zip_round_trip(tmp_path: Path) -> None:
    lock_path = ROOT / "infrastructure/distribution/image-lock.json"
    import json
    lock = json.loads(lock_path.read_text())["images"]
    pins = images.online_dependency_images(lock_path)
    assert set(pins) == set(SERVICES)
    for service in SERVICES:
        assert pins[service]["image_id"] == lock[service]["config_digest"]
        assert pins[service]["manifest_digest"] == lock[service]["manifest_digest"]
        assert pins[service]["image_id"] != lock[service]["image_id"]
        assert pins[service]["alias"] == lock[service]["alias"]
    assert cli.parser().parse_args(["build", "--version", VERSION]).package == "online"
    assert cli.parser().parse_args(["build", "--version", VERSION, "--package", "offline"]).package == "offline"
    altered = tmp_path / "altered-lock.json"
    bad = json.loads(lock_path.read_text())
    bad["images"]["tdengine"]["source"] = "mirror.example/tdengine:3.4.3.9"
    altered.write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="official repository"):
        images.online_dependency_images(altered)
    meta = fixture_manifest(profile="online")
    binaries = tmp_path / "binaries"
    binaries.mkdir()
    (binaries / "Setup-Windows.exe").write_bytes(b"MZ fixture")
    (binaries / "factorixctl-linux-amd64").write_bytes(b"\x7fELF fixture")
    fixture_archive = tmp_path / "fixture.tar.gz"
    fixture_archive.write_bytes(b"\x1f\x8b fixture")
    root = tmp_path / f"FactoriX-{VERSION}"
    packaging.assemble(ROOT, binaries, root, meta, {"packaging": "online"}, fixture_archive)
    archive = tmp_path / f"FactoriX-{VERSION}-linux-amd64-online.zip"
    packaging.make_zip(root, archive)
    assert archive.name.endswith("-online.zip")
    assert meta["schema_version"] == 2
    assert packaging.verify(archive) == meta
    readme = (root / "README.md").read_text(encoding="utf-8")
    notices = (root / "licenses/THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
    assert "does not bundle PostgreSQL" in readme
    assert "requests the exact pinned `tdengine/tsdb:3.4.3.9`" in readme
    assert "No dependency image is bundled or redistributed" in readme
    assert "This ZIP does not bundle PostgreSQL, RabbitMQ, TDengine" in notices
    assert lock["tdengine"]["config_digest"] in notices


def test_v2_exact_zip_rejects_type_shape_identity_and_alias_drift(tmp_path: Path) -> None:
    def changed(name, mutate):
        case = tmp_path / name
        case.mkdir()
        root, meta = bundle(case, profile="online")
        mutate(meta)
        _rewrite_manifest(root, meta)
        target = case / f"FactoriX-{VERSION}-linux-amd64-online.zip"
        packaging.make_zip(root, target)
        return target

    base = fixture_manifest(profile="online")
    cases = []
    cases.append(("bool_schema", changed("bool", lambda m: m.__setitem__("schema_version", True))))
    cases.append(("missing_pin", changed("missing", lambda m: m["images"]["postgres"].pop("manifest_digest"))))
    cases.append(("extra_field", changed("extra", lambda m: m["images"]["app"].__setitem__("unexpected", "x"))))
    cases.append(("bad_alias", changed("alias", lambda m: m["images"]["postgres"].__setitem__("alias", "Bad/Alias:latest"))))
    cases.append(("duplicate_config", changed("dup", lambda m: m["images"]["postgres"].__setitem__("image_id", base["images"]["app"]["image_id"]))))
    for name, target in cases:
        with pytest.raises(ValueError):
            packaging.verify(target)


def test_online_build_exports_only_app_and_merges_dependency_pins(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "releases"
    root.mkdir()
    src_lock = ROOT / "infrastructure/distribution/image-lock.json"
    app_config = "sha256:" + hashlib.sha256(b"online-app-config").hexdigest()
    app_manifest = "sha256:" + hashlib.sha256(b"online-app-manifest").hexdigest()
    app_alias = f"factorix/appliance:{VERSION}-ota-{COMMIT[:12]}"
    captured = {}
    original_make_manifest = manifest.make_manifest
    state = {"ids": [None, app_config]}

    def committed_source(repo, ref, dst):
        lock = dst / "infrastructure/distribution/image-lock.json"
        lock.parent.mkdir(parents=True)
        shutil.copyfile(src_lock, lock)
        bootstrap = dst / "apps/bootstrap/src"
        bootstrap.mkdir(parents=True)
        for name in ("ota-channel.txt", "ota-trust-root.json"):
            shutil.copyfile(ROOT / "apps/bootstrap/src" / name, bootstrap / name)
        return COMMIT

    monkeypatch.setattr(cli.source, "committed_source", committed_source)
    for attribute in ("require_capacity", "assert_local_engine", "ensure_builder", "build_launchers", "build_app"):
        monkeypatch.setattr(builder, attribute, lambda *a, **k: None)
    monkeypatch.setattr(images, "image_id", lambda alias: state["ids"].pop(0))
    monkeypatch.setattr(images, "inspect", lambda alias: {"Config": {"Labels": {"org.opencontainers.image.revision": COMMIT}}})
    monkeypatch.setattr(images, "locked_images", lambda lock: (_ for _ in ()).throw(AssertionError("online build must not export dependency images")))

    def export_images(created, media):
        assert set(created) == {"app"}
        assert created["app"]["alias"] == app_alias
        media.write_bytes(b"app-archive-fixture")
        return {"compressed_bytes": 19, "uncompressed_bytes": 19, "identities": {
            "app": {"alias": app_alias, "image_id": app_config, "manifest_digest": app_manifest}
        }}

    def remove_aliases(created):
        assert set(created) == {"app"}

    monkeypatch.setattr(images, "export_images", export_images)
    monkeypatch.setattr(images, "remove_export_aliases", remove_aliases)

    def make_manifest(source, version, commit, identities, packaging="offline"):
        captured["identities"] = dict(identities)
        captured["packaging"] = packaging
        return original_make_manifest(ROOT, version, commit, identities, packaging=packaging)

    monkeypatch.setattr(cli.manifest, "make_manifest", make_manifest)

    def assemble(source, binaries, bundle_root, meta, info, media):
        captured["manifest"] = meta
        captured["info"] = info

    def make_zip(bundle_root, target):
        target.write_bytes(b"online-zip-fixture")
        sidecar = target.with_suffix(target.suffix + ".sha256")
        sidecar.write_text(f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.name}\n", encoding="ascii")
        return sidecar

    monkeypatch.setattr(packaging, "assemble", assemble)
    monkeypatch.setattr(packaging, "make_zip", make_zip)
    monkeypatch.setattr(packaging, "verify", lambda path: captured["manifest"])
    args = types.SimpleNamespace(ref="HEAD", version=VERSION, platform="linux/amd64", package="online",
                                 output_root=root, skip_acceptance=True)
    result = cli.build(args, root)
    assert captured["packaging"] == "online"
    assert set(captured["identities"]) == {"app", "postgres", "rabbitmq", "tdengine"}
    expected_pins = images.online_dependency_images(src_lock)
    for service in SERVICES:
        assert captured["identities"][service] == expected_pins[service]
        assert captured["manifest"]["images"][service] == expected_pins[service]
    assert captured["info"]["packaging"] == "online"
    assert captured["info"]["dependency_pins"] == expected_pins
    assert result["zip"].endswith("-online.zip")


def _ws_frame(payload: bytes, opcode: int = 1) -> bytes:
    if len(payload) < 126:
        return bytes([0x80 | opcode, len(payload)]) + payload
    return bytes([0x80 | opcode, 126]) + len(payload).to_bytes(2, "big") + payload


class _FakeWSReader:
    def __init__(self, data: bytes) -> None:
        self.data = bytearray(data)
        self.closed = False

    def read(self, n: int) -> bytes:
        if not self.data:
            return b""
        out = bytes(self.data[:n])
        del self.data[:n]
        return out

    def close(self) -> None:
        self.closed = True


class _FakeWSSocket:
    def __init__(self, headers: bytes, frames: bytes) -> None:
        self.headers = bytearray(headers)
        self.frames = frames
        self.reader = None
        self.sent = b""
        self.closed = False

    def recv(self, n: int) -> bytes:
        if not self.headers:
            return b""
        out = bytes(self.headers[:n])
        del self.headers[:n]
        return out

    def makefile(self, mode: str) -> _FakeWSReader:
        assert mode == "rb"
        self.reader = _FakeWSReader(self.frames)
        return self.reader

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def close(self) -> None:
        self.closed = True


def test_websocket_probe_accepts_direct_and_batched_pong_contract(tmp_path: Path, monkeypatch) -> None:
    from tools.release import validation

    def probe(frames: bytes, status: str = "101 Switching Protocols"):
        fake = _FakeWSSocket(f"HTTP/1.1 {status}\r\n\r\n".encode("ascii"), frames)
        monkeypatch.setattr(validation.socket, "create_connection", lambda *a, **k: fake)
        result = validation._websocket_probe("http://127.0.0.1:18080", "session-token")
        assert fake.closed and fake.reader is not None and fake.reader.closed
        head, sep, tail = fake.sent.partition(b"\r\n\r\n")
        assert sep and b"GET /stream HTTP/1.1" in head
        assert b"Cookie: fx_session=session-token" in head
        assert b"Origin: http://127.0.0.1:18080" in head
        assert tail and tail[0] == 0x81 and tail[1] & 0x80
        length = tail[1] & 0x7F
        mask = tail[2:6]
        payload = bytes(value ^ mask[index % 4] for index, value in enumerate(tail[6:6 + length]))
        assert json.loads(payload) == {"op": "ping"}
        return result

    direct = probe(_ws_frame(b'{"type":"heartbeat"}') + _ws_frame(b'{"type":"pong","server_time":"t"}'))
    assert direct["status"] == 101 and direct["reply"]["type"] == "pong"
    batched = json.dumps({"type": "batch", "messages": [
        {"type": "heartbeat"}, {"type": "pong", "seq": 2}, "ignored",
    ]}).encode("utf-8")
    result = probe(
        _ws_frame(b"{broken") + _ws_frame(b"[1,2]") + _ws_frame(b"42")
        + _ws_frame(b'{"type":"batch","messages":"not-a-list"}') + _ws_frame(b'{"type":"error"}')
        + _ws_frame(batched)
    )
    assert result["reply"]["type"] == "pong" and result["reply"]["seq"] == 2
    with pytest.raises(RuntimeError, match="did not answer the ping within six frames"):
        probe(b"".join(_ws_frame(b'{"type":"heartbeat"}') for _ in range(6)))
    with pytest.raises(RuntimeError, match="closed before replying"):
        probe(_ws_frame(b"", opcode=8))
    fake = _FakeWSSocket(b"HTTP/1.1 401 Unauthorized\r\n\r\n", b"")
    monkeypatch.setattr(validation.socket, "create_connection", lambda *a, **k: fake)
    with pytest.raises(RuntimeError, match="upgrade rejected"):
        validation._websocket_probe("http://127.0.0.1:18080", "session-token")
    assert fake.closed


def test_deferred_online_probe_runs_before_package_deletion(tmp_path: Path, monkeypatch) -> None:
    from tools.release import validation

    def state_for(root: Path, profile: str):
        root.mkdir()
        (root / "setup-linux.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        state = validation.Acceptance.__new__(validation.Acceptance)
        state.package_root = root
        state.package_profile = profile
        state.extracted = [root]
        return state

    monkeypatch.setattr(validation, "RUNNER", "linux")
    root = tmp_path / "online"
    state = state_for(root, "online")
    events: list[str] = []
    state._linux_active_probe_gate = lambda: events.append(
        "present" if (state.package_root / "setup-linux.sh").is_file() else "missing"
    )
    assert state._finish_package_independence() == root
    assert events == ["present"] and not root.exists()
    assert state.package_root is None and state.extracted == []

    for runner, profile in (("linux", "offline"), ("windows", "online")):
        monkeypatch.setattr(validation, "RUNNER", runner)
        case_root = tmp_path / f"{runner}-{profile}"
        case = state_for(case_root, profile)
        case._linux_active_probe_gate = lambda: (_ for _ in ()).throw(AssertionError("probe must not run"))
        case._finish_package_independence()
        assert not case_root.exists() and case.package_root is None and case.extracted == []


def test_packaged_compose_disables_only_ota():
    template = (ROOT / "infrastructure/distribution/compose.template.yaml").read_text()
    enabled = packaging.render_compose(template, ota=True)
    disabled = packaging.render_compose(template, ota=False)
    assert enabled.count("FACTORIX_UPDATE_") == 2
    assert "source: ./update-control" in enabled and "./update-control" not in disabled
    assert "update-secret" in enabled
    assert "FACTORIX_UPDATE_" not in disabled and "update-secret" not in disabled
    for credential in ("database-url", "rabbitmq-url", "tdengine-dsn", "data-key", "bootstrap-token"):
        assert f"./runtime-secrets/{credential}" in disabled
    with pytest.raises(ValueError, match="delimiter|four OTA"):
        packaging.render_compose(template.replace("# OTA-END", "# missing", 1), ota=False)
    with pytest.raises(ValueError, match="Unexpected OTA declaration"):
        packaging.render_compose(template + "# update-secret\n", ota=False)


@pytest.mark.parametrize("action", ["success", "rollback", "protected", "wrong_hash", "duplicate", "offline", "skip", "failed_report"])
def test_rebuild_promotion_preserves_previous_identity(tmp_path, monkeypatch, action):
    root = tmp_path / "releases"
    version = "1.0.0"
    zip_name = f"FactoriX-{version}-linux-amd64-online.zip"
    old = root / "qualified" / version
    old.mkdir(parents=True)
    # The historical media predates OTA. Rebuild eligibility must not follow
    # the current embedded trust pin when reconstructing this fixture.
    old_tree, original = bundle(tmp_path / "old", version, profile="online")
    original["capabilities"]["ota"] = False
    _rewrite_manifest(old_tree, original)
    packaging.make_zip(old_tree, old / zip_name)
    previous = packaging.verify_qualified_zip(old / zip_name, max_bytes=10**7)
    old_sha = previous.zip_sha256
    entry = {"sha256": old_sha, "source_commit": COMMIT, "state": "qualified",
             "platform_qualification": {"linux": "PASS", "windows": "NOT_RUN"}}
    index = {"schema_version": 1, "releases": {version: entry}}
    if action == "protected":
        entry["distributed"] = True
    inventory.write_index(root, index)
    build_id = "f" * 32
    new_commit = "e" * 40
    candidate = root / "candidates" / f"{version}-r{build_id}"
    candidate.mkdir(parents=True)
    new_tree, meta = bundle(tmp_path / "new", version, new_commit, profile="online")
    meta["capabilities"]["ota"] = False
    meta["images"]["app"]["alias"] = f"factorix/appliance:{version}-r{build_id}"
    _rewrite_manifest(new_tree, meta)
    packaging.make_zip(new_tree, candidate / zip_name)
    new = packaging.verify_qualified_zip(candidate / zip_name, max_bytes=10**7)
    assert new.manifest["version"] == previous.manifest["version"] == version
    assert new.package_fingerprint != previous.package_fingerprint
    sha = new.zip_sha256
    status = "FAIL" if action == "failed_report" else "PASS"
    (candidate / "acceptance-report.json").write_text(json.dumps({"status": status, "version": version,
        "source_commit": new_commit, "build_id": build_id, "sha256": sha, "zip_bytes": new.zip_length}))
    after = {**entry, "source_commit": new_commit, "sha256": sha, "build_id": build_id,
             "supersedes_sha256": "0" * 64 if action == "wrong_hash" else old_sha}
    archived = root / "reports" / "superseded" / version / old_sha
    if action in {"duplicate", "offline", "skip"}:
        monkeypatch.setattr(builder, "require_capacity", lambda *a: None)
        monkeypatch.setattr(builder, "assert_local_engine", lambda *a: None)
        opt = [] if action == "duplicate" else ["--rebuild-from-sha256", old_sha]
        opt += {"duplicate": [], "offline": ["--package", "offline"], "skip": ["--skip-acceptance"]}[action]
        args = cli.parser().parse_args(["build", "--version", version, *opt])
        assert cli.parser().parse_args(["build", "--version", "1.0.1"]).rebuild_from_sha256 is None
        with pytest.raises((ValueError, FileExistsError), match="already exists|requires online"):
            cli.build(args, root)
    elif action == "success":
        assert inventory.promote_rebuild(root, candidate, version, index, after) == old
        assert inventory.read_index(root)["releases"][version] == after
        assert packaging.digest(old / zip_name) == sha
        assert packaging.digest(archived / zip_name) == old_sha
        assert not candidate.exists()
        return
    else:
        if action == "rollback":
            def abort(*args):
                raise OSError("index write failed")
            monkeypatch.setattr(inventory, "write_index", abort)
        with pytest.raises((ValueError, OSError), match="pinned|SHA-256|index write failed|qualification evidence"):
            inventory.promote_rebuild(root, candidate, version, index, after)
    assert inventory.read_index(root)["releases"][version] == entry
    assert index["releases"][version] == entry
    assert packaging.digest(old / zip_name) == old_sha
    assert packaging.digest(candidate / zip_name) == sha
    assert not archived.exists()


def test_interrupted_rebuild_fails_closed(tmp_path):
    root = tmp_path / "releases"
    root.mkdir()
    (root / ".rebuild-pending.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="interrupted"):
        inventory.read_index(root)


def test_acceptance_does_not_probe_unrelated_services_by_default(monkeypatch):
    from tools.release import validation

    monkeypatch.delenv("FACTORIX_ACCEPTANCE_PROBE_8080", raising=False)
    monkeypatch.setattr(validation, "Http", lambda *_: pytest.fail("Unrequested host probe"))
    assert validation.Acceptance._probe_8080(None)["disabled"] is True


@pytest.mark.parametrize("kind", ["containers", "networks", "volumes"])
def test_probe_checks_identity_even_when_totals_match(kind: str) -> None:
    from tools.release.validation import _verify_probe_inventory

    before = {"containers": [], "networks": [], "volumes": []}
    before[kind] = [{"id": "old", "name": "service", "created": "old"}]
    _verify_probe_inventory(before, before)
    replacement = {**before, kind: [{"id": "new", "name": "service", "created": "new"}]}
    with pytest.raises(RuntimeError, match="Added .*new.*removed .*old"):
        _verify_probe_inventory(before, replacement)
    with pytest.raises(RuntimeError, match="removed .*old"):
        _verify_probe_inventory(before, {**before, kind: []})


@pytest.mark.parametrize("second_status", ["401", "503", "200", "error"])
def test_rabbitmq_probe_uses_stdin_and_requires_explicit_rejection(monkeypatch, second_status):
    from tools.release.validation import Acceptance

    probe = object.__new__(Acceptance)
    fixture = "-leading-dash-fixture"
    monkeypatch.setattr(probe, "_container", lambda instance, service: {"Id": "app-id"})
    calls = []

    def docker(*args, stdin, timeout):
        assert fixture not in " ".join(args)
        calls.append(stdin)
        status = "200" if len(calls) == 1 else second_status
        return {"stdout": status + "\n", "stderr": fixture, "returncode": int(status == "error")}

    monkeypatch.setattr(probe, "docker", docker)
    instance = {"rmq_user": "fixture", "rmq_password": fixture}
    if second_status == "401":
        report = probe._rabbitmq_auth(instance)
        assert report["wrong_password_detail"] == "HTTP 401"
        assert fixture not in str(report)
    else:
        with pytest.raises(RuntimeError) as error:
            probe._rabbitmq_auth(instance)
        assert fixture not in str(error.value)
    assert calls[0] == b"fixture:-leading-dash-fixture"
    assert calls[1] != calls[0]
