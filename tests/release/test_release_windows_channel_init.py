"""Native Windows atomic initial TUF metadata tests with ephemeral synthetic keys."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import channel as ch  # noqa: E402
from tools.release import channel_keys, cli, windows_channel_init, windows_key_acl  # noqa: E402
from tools.release.channel_store import MAX_METADATA_FILE_BYTES, StaticRepositoryStore, StoreError  # noqa: E402

tuf_exceptions = pytest.importorskip("tuf.api.exceptions")
fetcher_module = pytest.importorskip("tuf.ngclient.fetcher")

INITIAL_FILES = (
    "1.root.json",
    "root.json",
    "1.targets.json",
    "1.snapshot.json",
    "timestamp.json",
)
pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Native Windows TUF initialization requires Windows"
)


def current_sid() -> str:
    output = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True)
    sid = output.strip().rsplit(",", 1)[-1].strip().strip('"')
    assert sid.startswith("S-1-"), "unexpected whoami SID format"
    return sid


def set_owner_only(path: Path, is_dir: bool) -> None:
    icacls = shutil.which("icacls")
    assert icacls, "icacls is required for task-owned ACL fixture setup"
    grant = f"*{current_sid()}:(OI)(CI)F" if is_dir else f"*{current_sid()}:F"
    subprocess.run(
        [icacls, str(path), "/inheritance:r", "/grant:r", grant, "/Q"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True)
    set_owner_only(path, True)
    return path


def generate_role_keys(tmp_path: Path) -> dict[str, Path]:
    root_dir = private_dir(tmp_path / "root-keys")
    signing_dir = private_dir(tmp_path / "signing-keys")
    paths: dict[str, Path] = {}
    for role in ch.ROLES:
        directory = root_dir if role == "root" else signing_dir
        channel_keys.generate_role_key(role, directory)
        paths[role] = directory / f"{role}.pem"
    return paths


def make_signers() -> dict[str, list[object]]:
    return {role: [ch.CryptoSigner.generate_ed25519()] for role in ch.ROLES}


def cli_args(keys: dict[str, Path], repository: Path, channel: str = "staging") -> list[str]:
    return [
        "channel", "init",
        "--repository", str(repository),
        "--channel", channel,
        "--root-key", str(keys["root"]),
        "--targets-key", str(keys["targets"]),
        "--snapshot-key", str(keys["snapshot"]),
        "--timestamp-key", str(keys["timestamp"]),
    ]


def assert_protected_tree(root: Path, channel: str) -> None:
    metadata = root / channel / "metadata"
    windows_key_acl._check_acl(root / channel, "directory")
    windows_key_acl._check_acl(metadata, "directory")
    assert sorted(p.name for p in metadata.iterdir()) == sorted(INITIAL_FILES)
    for name in INITIAL_FILES:
        path = metadata / name
        assert windows_key_acl.read_owner_only_key(path, MAX_METADATA_FILE_BYTES)


class _ProtectedMetadataFetcher(fetcher_module.FetcherInterface):
    def __init__(self, metadata_dir: Path):
        self.metadata_dir = metadata_dir

    def _fetch(self, url: str):
        if not isinstance(url, str) or not url.startswith("https://unused.invalid/metadata/"):
            raise tuf_exceptions.DownloadHTTPError(str(url), 404)
        name = url.rsplit("/", 1)[-1]
        if name not in INITIAL_FILES:
            raise tuf_exceptions.DownloadHTTPError(name, 404)
        try:
            data = windows_key_acl.read_owner_only_key(
                self.metadata_dir / name, MAX_METADATA_FILE_BYTES
            )
        except windows_key_acl.WindowsKeyPolicyError as exc:
            raise tuf_exceptions.DownloadError(str(exc)) from None
        return iter([data])


def verify_initial_tuf(metadata_dir: Path, cache_dir: Path, bootstrap: bytes):
    meta_cache = cache_dir / "metadata"
    target_cache = cache_dir / "targets"
    meta_cache.mkdir(parents=True)
    target_cache.mkdir(parents=True)
    updater = ch.Updater(
        metadata_dir=str(meta_cache),
        metadata_base_url="https://unused.invalid/metadata/",
        target_dir=str(target_cache),
        target_base_url="https://unused.invalid/targets/",
        fetcher=_ProtectedMetadataFetcher(metadata_dir),
        bootstrap=bootstrap,
    )
    updater.refresh()
    for role in ch.ROLES:
        cached = ch.Metadata.from_bytes((meta_cache / f"{role}.json").read_bytes())
        assert cached.signed.version == 1
    assert updater.get_targetinfo(ch.pointer_target_path("staging")) is None
    return updater


def test_windows_init_cli_produces_verified_protected_initial_tuf(tmp_path: Path, capsys) -> None:
    keys = generate_role_keys(tmp_path)
    repository = private_dir(tmp_path / "repo")

    code = cli.main(cli_args(keys, repository) + ["--dry-run"])
    assert code == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["status"] == "planned"
    assert planned["dry_run"] is True
    assert list(repository.iterdir()) == []

    code = cli.main(cli_args(keys, repository) + ["--apply"])
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "initialized"
    assert result["written"] == list(INITIAL_FILES)
    assert result["metadata_versions"] == {role: 1 for role in ch.ROLES}
    assert result["root_keyids"] == [ch.load_signer(keys["root"]).public_key.keyid]
    expected_ids = {
        role: [ch.load_signer(keys[role]).public_key.keyid] for role in ch.ROLES
    }
    assert result["role_keyids"] == expected_ids
    assert result["thresholds"] == {role: 1 for role in ch.ROLES}
    assert [p.name for p in repository.iterdir()] == ["staging"]
    assert_protected_tree(repository, "staging")

    metadata = repository / "staging" / "metadata"
    root_bytes = (metadata / "root.json").read_bytes()
    assert root_bytes == (metadata / "1.root.json").read_bytes()
    root_signed = ch.Metadata.from_bytes(root_bytes).signed
    for role in ch.ROLES:
        assert root_signed.roles[role].keyids == expected_ids[role]
        assert root_signed.roles[role].threshold == 1
    verify_initial_tuf(metadata, tmp_path / "verify-cache", root_bytes)

    targets_path = metadata / "1.targets.json"
    original = targets_path.read_bytes()
    document = json.loads(original)
    document["signed"]["version"] = 2
    tampered = json.dumps(document, separators=(",", ":")).encode()
    assert tampered != original
    targets_path.write_bytes(tampered)
    with pytest.raises(tuf_exceptions.RepositoryError):
        verify_initial_tuf(metadata, tmp_path / "tampered-cache", root_bytes)


def test_windows_init_refuses_existing_acl_issues_stable_and_bad_inputs(tmp_path: Path) -> None:
    signers = make_signers()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    good_repo = private_dir(tmp_path / "good")
    existing = good_repo / "staging"
    existing.mkdir()
    sentinel = existing / "keep.txt"
    sentinel.write_bytes(b"task-owned preexisting channel sentinel")
    sentinel_hash = hashlib.sha256(sentinel.read_bytes()).hexdigest()
    with pytest.raises(FileExistsError, match="already initialized"):
        ch.initialize_repository(good_repo, "staging", role_signers=signers, apply=True, now=now)
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == sentinel_hash
    assert [p.name for p in good_repo.iterdir()] == ["staging"]

    with pytest.raises(ch.PolicyError, match="Stable|stable"):
        ch.initialize_repository(good_repo, "stable", role_signers=signers, apply=True, now=now)

    broad = private_dir(tmp_path / "broad")
    icacls = shutil.which("icacls")
    assert icacls
    subprocess.run(
        [icacls, str(broad), "/grant", "*S-1-1-0:R", "/Q"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    with pytest.raises(StoreError, match="owner-only protected ACL"):
        ch.initialize_repository(broad, "staging", role_signers=signers, apply=True, now=now)
    assert list(broad.iterdir()) == []

    inherited = tmp_path / "inherited"
    inherited.mkdir()
    with pytest.raises(StoreError, match="owner-only protected ACL"):
        ch.initialize_repository(inherited, "staging", role_signers=signers, apply=True, now=now)
    assert list(inherited.iterdir()) == []

    clean_repo = private_dir(tmp_path / "clean")
    valid_files = {name: b"public test metadata bytes" for name in INITIAL_FILES}
    bad_sets = [
        {name: valid_files[name] for name in INITIAL_FILES[1:]},
        {**valid_files, "extra.json": b"x"},
        {**valid_files, "root.json": b""},
        {**valid_files, "root.json": b"x" * (MAX_METADATA_FILE_BYTES + 1)},
    ]
    for bad in bad_sets:
        with pytest.raises(StoreError, match="metadata"):
            windows_channel_init.initialize_channel_directory(clean_repo, "staging", bad)
    with pytest.raises(StoreError, match="Stable|stable"):
        windows_channel_init.initialize_channel_directory(clean_repo, "stable", valid_files)
    for bad_path in (
        Path(str(clean_repo) + "\\..\\clean"),
        Path("relative\\repo"),
        Path(str(clean_repo) + "\\root.pem:stream"),
        Path(str(tmp_path / "missing")),
    ):
        with pytest.raises(StoreError) as caught:
            windows_channel_init.initialize_channel_directory(bad_path, "staging", valid_files)
        message = str(caught.value)
        assert str(tmp_path) not in message
        assert current_sid() not in message
    assert list(clean_repo.iterdir()) == []

    class CustomStore(StaticRepositoryStore):
        pass

    with pytest.raises(ch.PolicyError, match="Custom StaticRepositoryStore"):
        ch.initialize_repository(
            CustomStore(private_dir(tmp_path / "custom")),
            "staging",
            role_signers=signers,
            apply=True,
            now=now,
        )


def test_windows_init_cli_refuses_directory_inside_or_above_git_worktree(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    keys = generate_role_keys(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    inside = private_dir(source / "repo")
    monkeypatch.setattr(cli, "REPO", source)
    assert cli.main(cli_args(keys, inside) + ["--apply"]) == 1
    assert "outside the Git worktree" in capsys.readouterr().err
    assert list(inside.iterdir()) == []

    outer = private_dir(tmp_path / "outer")
    monkeypatch.setattr(cli, "REPO", outer / "nested" / "source")
    assert cli.main(cli_args(keys, outer) + ["--apply"]) == 1
    assert "outside the Git worktree" in capsys.readouterr().err
    assert list(outer.iterdir()) == []


def test_windows_init_failure_cleans_owned_stage_and_allows_retry(tmp_path: Path, monkeypatch) -> None:
    keys = generate_role_keys(tmp_path)
    signers = {role: [ch.load_signer(keys[role])] for role in ch.ROLES}
    repository = private_dir(tmp_path / "repo")
    sentinel = repository / "keep.txt"
    sentinel.write_bytes(b"task-owned unrelated sentinel")
    sentinel_hash = hashlib.sha256(sentinel.read_bytes()).hexdigest()
    now = datetime.now(timezone.utc).replace(microsecond=0)

    original_write = windows_key_acl.write_owner_only_key
    calls = 0

    def fail_third_write(path: Path, data: bytes, maximum: int):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise windows_key_acl.WindowsKeyPolicyError("synthetic write failure")
        return original_write(path, data, maximum)

    monkeypatch.setattr(windows_key_acl, "write_owner_only_key", fail_third_write)
    with pytest.raises(StoreError, match="could not be created safely"):
        ch.initialize_repository(repository, "staging", role_signers=signers, apply=True, now=now)
    assert [p.name for p in repository.iterdir()] == ["keep.txt"]
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == sentinel_hash
    monkeypatch.setattr(windows_key_acl, "write_owner_only_key", original_write)

    monkeypatch.setattr(windows_channel_init, "_move_exclusive", lambda *_args: False)
    with pytest.raises(StoreError, match="could not be published atomically"):
        ch.initialize_repository(repository, "staging", role_signers=signers, apply=True, now=now)
    assert [p.name for p in repository.iterdir()] == ["keep.txt"]
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == sentinel_hash
    assert not (repository / "staging").exists()
    monkeypatch.undo()

    result = ch.initialize_repository(repository, "staging", role_signers=signers, apply=True, now=now)
    assert result["status"] == "initialized"
    assert sorted(p.name for p in repository.iterdir()) == ["keep.txt", "staging"]
    assert_protected_tree(repository, "staging")


def test_windows_init_requests_cleanup_failure_instead_of_claiming_cleanup(tmp_path: Path, monkeypatch) -> None:
    signers = make_signers()
    repository = private_dir(tmp_path / "repo")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    original_write = windows_key_acl.write_owner_only_key
    original_matches = windows_channel_init._matches_identity
    calls: list[str] = []
    write_calls = 0

    def fail_third_write(path: Path, data: bytes, maximum: int):
        nonlocal write_calls
        write_calls += 1
        if write_calls == 3:
            raise windows_key_acl.WindowsKeyPolicyError("synthetic write failure")
        return original_write(path, data, maximum)

    def reject_stage_identity(path: str, expected: os.stat_result, *, directory: bool) -> bool:
        calls.append(path)
        if directory and Path(path).parent == repository:
            return False
        return original_matches(path, expected, directory=directory)

    monkeypatch.setattr(windows_key_acl, "write_owner_only_key", fail_third_write)
    monkeypatch.setattr(windows_channel_init, "_matches_identity", reject_stage_identity)
    with pytest.raises(StoreError, match="cleanup could not be completed safely"):
        ch.initialize_repository(repository, "staging", role_signers=signers, apply=True, now=now)
    assert not (repository / "staging").exists()
    leftovers = [p for p in repository.iterdir() if p.name.startswith("fx-tuf-init-")]
    assert len(leftovers) == 1
    assert calls == [str(leftovers[0])]
    metadata_files = sorted(p.name for p in (leftovers[0] / "metadata").iterdir())
    assert metadata_files == ["1.root.json", "root.json"]
    for name in metadata_files:
        assert (leftovers[0] / "metadata" / name).stat().st_size > 0
    monkeypatch.undo()
    shutil.rmtree(leftovers[0])


def test_windows_initializers_race_atomically_publishes_one_complete_channel(tmp_path: Path) -> None:
    repository = private_dir(tmp_path / "repo")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    first_signers = make_signers()
    second_signers = make_signers()
    barrier = threading.Barrier(2)

    def initialize(signers):
        barrier.wait(timeout=15)
        try:
            result = ch.initialize_repository(
                repository, "staging", role_signers=signers, apply=True, now=now
            )
            return "ok", result["root_keyids"][0]
        except FileExistsError:
            return "exists", None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(initialize, first_signers), pool.submit(initialize, second_signers)]
        outcomes = [future.result(timeout=120) for future in futures]
    assert sorted(kind for kind, _key in outcomes) == ["exists", "ok"]
    winner_key_id = next(key for kind, key in outcomes if kind == "ok")
    assert sorted(p.name for p in repository.iterdir()) == ["staging"]
    assert_protected_tree(repository, "staging")
    root_bytes = (repository / "staging" / "metadata" / "root.json").read_bytes()
    verified_root = ch.Metadata.from_bytes(root_bytes)
    assert verified_root.signed.roles["root"].keyids == [winner_key_id]
    verify_initial_tuf(repository / "staging" / "metadata", tmp_path / "race-cache", root_bytes)
