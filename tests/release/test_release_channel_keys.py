"""Owner-local POSIX key generation tests using ephemeral test keys only."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import channel as ch  # noqa: E402
from tools.release import channel_keys, cli  # noqa: E402


pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="POSIX keygen permissions and symlink fixtures require POSIX"
)


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def test_owner_local_keygen_creates_distinct_role_keys_and_initializes_tuf(tmp_path: Path) -> None:
    root_dir = private_dir(tmp_path / "root-keys")
    signing_dir = private_dir(tmp_path / "signing-keys")
    signers = {}
    key_ids = set()
    for role in ch.ROLES:
        directory = root_dir if role == "root" else signing_dir
        result = channel_keys.generate_role_key(role, directory)
        assert result["status"] == "generated"
        assert result["role"] == role
        assert result["filename"] == f"{role}.pem"
        assert result["storage"] == "owner_only_local_posix"
        assert result["disk_encryption_verified"] is False
        assert result["key_id"] not in key_ids
        key_ids.add(result["key_id"])
        assert "PRIVATE KEY" not in json.dumps(result)
        key_path = directory / f"{role}.pem"
        assert stat.S_IMODE(key_path.lstat().st_mode) == 0o600
        assert stat.S_IMODE(directory.lstat().st_mode) == 0o700
        signer = ch.load_signer(key_path)
        assert signer.public_key.keyid == result["key_id"]
        signers[role] = [signer]
    repository = tmp_path / "tuf-repository"
    now = datetime.now(timezone.utc).replace(microsecond=0)
    initialized = ch.initialize_repository(
        repository, "staging", role_signers=signers, apply=True, now=now, ttls={}
    )
    assert initialized["status"] == "initialized"
    assert (repository / "staging" / "metadata" / "root.json").is_file()


def test_keygen_requires_explicit_apply_and_never_writes_before_it(tmp_path: Path, capsys) -> None:
    directory = private_dir(tmp_path / "keys")
    code = cli.main(["channel", "keygen", "--role", "root", "--key-dir", str(directory)])
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "requires --apply" in captured.err
    assert list(directory.iterdir()) == []

    code = cli.main(["channel", "keygen", "--role", "root", "--key-dir", str(directory), "--apply"])
    assert code == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["status"] == "generated"
    assert "PRIVATE KEY" not in captured.out
    assert "PRIVATE KEY" not in captured.err
    assert (directory / "root.pem").is_file()


def test_keygen_refuses_existing_files_symlinks_insecure_dirs_and_traversal(tmp_path: Path) -> None:
    directory = private_dir(tmp_path / "keys")
    first = channel_keys.generate_role_key("targets", directory)
    key_path = directory / "targets.pem"
    original = key_path.read_bytes()
    original_hash = hashlib.sha256(original).hexdigest()
    with pytest.raises(ch.PolicyError, match="already exists"):
        channel_keys.generate_role_key("targets", directory)
    assert hashlib.sha256(key_path.read_bytes()).hexdigest() == original_hash
    assert ch.load_signer(key_path).public_key.keyid == first["key_id"]

    insecure = tmp_path / "insecure"
    insecure.mkdir(mode=0o755)
    insecure.chmod(0o755)
    with pytest.raises(ch.PolicyError, match="owner-only"):
        channel_keys.generate_role_key("snapshot", insecure)
    assert not (insecure / "snapshot.pem").exists()

    real = private_dir(tmp_path / "real")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(ch.PolicyError, match="symlinks"):
        channel_keys.generate_role_key("timestamp", alias)
    assert list(real.iterdir()) == []

    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_bytes(b"do-not-touch")
    (directory / "root.pem").symlink_to(sentinel)
    with pytest.raises(ch.PolicyError, match="already exists"):
        channel_keys.generate_role_key("root", directory)
    assert sentinel.read_bytes() == b"do-not-touch"
    assert (directory / "root.pem").is_symlink()

    with pytest.raises(ch.PolicyError, match="parent traversal"):
        channel_keys.generate_role_key("root", directory / ".." / "keys")


def test_keygen_cli_rejects_directories_inside_or_above_git_worktree(tmp_path: Path, monkeypatch, capsys) -> None:
    source = tmp_path / "source-repo"
    source.mkdir()
    monkeypatch.setattr(cli, "REPO", source)
    inside = private_dir(source / "keys")
    code = cli.main(["channel", "keygen", "--role", "root", "--key-dir", str(inside), "--apply"])
    assert code == 1
    assert "separate from the Git worktree" in capsys.readouterr().err
    assert list(inside.iterdir()) == []

    parent = tmp_path
    parent.chmod(0o700)
    code = cli.main(["channel", "keygen", "--role", "root", "--key-dir", str(parent), "--apply"])
    assert code == 1
    assert "separate from the Git worktree" in capsys.readouterr().err
    assert not (parent / "root.pem").exists()


def test_keygen_rolls_back_only_its_new_file_and_rejects_wrong_owner_or_platform(
    tmp_path: Path, monkeypatch
) -> None:
    directory = private_dir(tmp_path / "keys")
    sentinel = directory / "keep.txt"
    sentinel.write_bytes(b"sentinel")
    sentinel.chmod(0o600)

    def failing_fsync(_fd: int) -> None:
        raise OSError("synthetic fsync failure")

    monkeypatch.setattr(channel_keys.os, "fsync", failing_fsync)
    with pytest.raises(OSError, match="synthetic fsync failure"):
        channel_keys.generate_role_key("snapshot", directory)
    assert not (directory / "snapshot.pem").exists()
    assert sentinel.read_bytes() == b"sentinel"

    monkeypatch.undo()
    monkeypatch.setattr(channel_keys.os, "geteuid", lambda: -1)
    with pytest.raises(ch.PolicyError, match="effective user"):
        channel_keys.generate_role_key("snapshot", directory)
    assert not (directory / "snapshot.pem").exists()
    assert sentinel.read_bytes() == b"sentinel"

    monkeypatch.setattr(channel_keys, "_supported", lambda: False)
    with pytest.raises(ch.PolicyError, match="protected local POSIX"):
        channel_keys.generate_role_key("root", directory)
    assert not (directory / "root.pem").exists()
