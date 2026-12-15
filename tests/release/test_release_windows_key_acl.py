"""Native Windows owner-only ACL tests with task-owned ephemeral key files."""
from __future__ import annotations

import importlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import windows_key_acl  # noqa: E402
from tools.release import channel as ch  # noqa: E402
from tools.release import channel_keys, cli  # noqa: E402


pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Native Windows ACL verification requires Windows"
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


def owner_only_fixture(tmp_path: Path, data: bytes = b"O:owner-only fixture bytes") -> tuple[Path, Path]:
    directory = tmp_path / "keys"
    directory.mkdir(parents=True)
    set_owner_only(directory, True)
    key = directory / "root.pem"
    key.write_bytes(data)
    set_owner_only(key, False)
    return directory, key


def test_windows_owner_only_key_is_read_and_policy_errors_do_not_leak(tmp_path: Path) -> None:
    directory, key = owner_only_fixture(tmp_path, b"public test fixture bytes")
    assert windows_key_acl.read_owner_only_key(key, 1024) == b"public test fixture bytes"
    sid = current_sid()

    for bad, expected in [
        (tmp_path / "missing.pem", "unavailable"),
        (directory, "regular file"),
        (directory / ".." / "keys" / "root.pem", "parent traversal"),
    ]:
        with pytest.raises(windows_key_acl.WindowsKeyPolicyError) as caught:
            windows_key_acl.read_owner_only_key(bad, 1024)
        message = str(caught.value)
        assert expected in message
        assert str(tmp_path) not in message
        assert sid not in message
        assert "public test fixture bytes" not in message

    too_small = owner_only_fixture(tmp_path / "bound", b"12345")[1]
    with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match="empty|exceeds"):
        windows_key_acl.read_owner_only_key(too_small, 4)
    empty_file = owner_only_fixture(tmp_path / "empty", b"")[1]
    with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match="empty|exceeds"):
        windows_key_acl.read_owner_only_key(empty_file, 4)


def test_windows_broad_or_inherited_acl_is_rejected(tmp_path: Path) -> None:
    directory, key = owner_only_fixture(tmp_path)
    icacls = shutil.which("icacls")
    assert icacls
    subprocess.run(
        [icacls, str(key), "/grant", "*S-1-1-0:R", "/Q"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match="owner-only protected ACL"):
        windows_key_acl.read_owner_only_key(key, 1024)

    directory2, key2 = owner_only_fixture(tmp_path / "parent")
    subprocess.run(
        [icacls, str(directory2), "/grant", "*S-1-1-0:R", "/Q"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match="owner-only protected ACL"):
        windows_key_acl.read_owner_only_key(key2, 1024)

    inherited_dir = tmp_path / "inherited"
    inherited_dir.mkdir()
    set_owner_only(inherited_dir, True)
    inherited_file = inherited_dir / "root.pem"
    inherited_file.write_bytes(b"inherited fixture bytes")
    # Inherits the parent's ACE; it is not explicitly protected on the file itself.
    with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match="owner-only protected ACL"):
        windows_key_acl.read_owner_only_key(inherited_file, 1024)


def test_windows_reparse_link_is_rejected_when_supported(tmp_path: Path) -> None:
    _directory, key = owner_only_fixture(tmp_path)
    link = tmp_path / "link.pem"
    try:
        link.symlink_to(key)
    except (OSError, NotImplementedError):
        pytest.skip("Creating a Windows symlink is not permitted in this environment")
    with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match="link|reparse"):
        windows_key_acl.read_owner_only_key(link, 1024)


def test_load_signer_uses_windows_acl_check_before_parsing(tmp_path: Path, monkeypatch) -> None:
    directory, key = owner_only_fixture(tmp_path, b"not a pem")
    icacls = shutil.which("icacls")
    assert icacls
    subprocess.run(
        [icacls, str(key), "/grant", "*S-1-1-0:R", "/Q"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    ch = importlib.import_module("tools.release.channel")
    monkeypatch.setattr(ch, "require_tuf", lambda: None)
    with pytest.raises(ch.PolicyError, match="owner-only protected ACL"):
        ch.load_signer(key)

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    class FakeSigner:
        def __init__(self, private_key):
            self.private_key = private_key
            self.public_key = type("PublicKey", (), {"keyid": "synthetic-key-id"})()

    monkeypatch.setattr(ch, "serialization", serialization)
    monkeypatch.setattr(ch, "CryptoSigner", FakeSigner)
    pem = ed25519.Ed25519PrivateKey.generate().private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    key.unlink()
    key.write_bytes(pem)
    set_owner_only(key, False)
    loaded = ch.load_signer(key)
    assert loaded.public_key.keyid == "synthetic-key-id"


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True)
    set_owner_only(path, True)
    return path


def test_windows_cli_keygen_creates_distinct_real_role_keys_and_loads(tmp_path: Path, capsys) -> None:
    signing_dir = private_dir(tmp_path / "signing-keys")
    root_dir = private_dir(tmp_path / "root-keys")
    code = cli.main(["channel", "keygen", "--role", "root", "--key-dir", str(signing_dir)])
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "requires --apply" in captured.err
    assert list(signing_dir.iterdir()) == []

    key_ids = set()
    for role in ch.ROLES:
        directory = root_dir if role == "root" else signing_dir
        code = cli.main(
            ["channel", "keygen", "--role", role, "--key-dir", str(directory), "--apply"]
        )
        assert code == 0
        captured = capsys.readouterr()
        assert "PRIVATE KEY" not in captured.out
        assert "PRIVATE KEY" not in captured.err
        result = json.loads(captured.out)
        assert result["status"] == "generated"
        assert result["role"] == role
        assert result["filename"] == f"{role}.pem"
        assert result["storage"] == "owner_only_local_ntfs"
        assert result["disk_encryption_verified"] is False
        assert result["key_id"] not in key_ids
        key_ids.add(result["key_id"])
        key_path = directory / f"{role}.pem"
        assert key_path.lstat().st_nlink == 1
        assert not key_path.is_symlink()
        assert windows_key_acl.read_owner_only_key(key_path, ch.MAX_KEY_FILE_BYTES)
        loaded = ch.load_signer(key_path)
        assert loaded.public_key.keyid == result["key_id"]


def test_windows_keygen_refuses_broad_or_inherited_parent_without_creating(tmp_path: Path) -> None:
    broad = private_dir(tmp_path / "broad")
    icacls = shutil.which("icacls")
    assert icacls
    subprocess.run(
        [icacls, str(broad), "/grant", "*S-1-1-0:R", "/Q"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    sid = current_sid()
    with pytest.raises(ch.PolicyError, match="owner-only protected ACL") as caught:
        channel_keys.generate_role_key("root", broad)
    message = str(caught.value)
    assert str(tmp_path) not in message
    assert sid not in message
    assert not (broad / "root.pem").exists()

    inherited = tmp_path / "inherited"
    inherited.mkdir()
    with pytest.raises(ch.PolicyError, match="owner-only protected ACL"):
        channel_keys.generate_role_key("root", inherited)
    assert not (inherited / "root.pem").exists()


def test_windows_owner_only_writer_rejects_unsafe_or_bounded_paths(tmp_path: Path) -> None:
    directory = private_dir(tmp_path / "keys")
    sid = current_sid()
    raw_dir = str(directory)
    cases = [
        (raw_dir + "\\root.pem:stream", "ambiguous or reserved"),
        (raw_dir + "\\CON", "ambiguous or reserved"),
        (raw_dir + "\\root.pem ", "ambiguous or reserved"),
        (raw_dir + "\\root.pem.", "ambiguous or reserved"),
        (raw_dir + "\\..\\keys\\root.pem", "ambiguous or reserved"),
        ("relative\\root.pem", "conventional absolute"),
        ("C:relative\\root.pem", "conventional absolute"),
        ("\\\\server\\share\\keys\\root.pem", "conventional absolute"),
        ("\\Device\\HarddiskVolume1\\root.pem", "conventional absolute"),
        (str(directory / "missing") + "\\root.pem", "parent path could not be opened"),
    ]
    for bad, expected in cases:
        with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match=expected) as caught:
            windows_key_acl.write_owner_only_key(bad, b"public fixture bytes", 1024)
        message = str(caught.value)
        assert raw_dir not in message
        assert sid not in message
        assert "public fixture bytes" not in message
    for data, maximum in [(b"", 16), (b"12345", 4)]:
        with pytest.raises(windows_key_acl.WindowsKeyPolicyError, match="empty|exceeds"):
            windows_key_acl.write_owner_only_key(directory / "root.pem", data, maximum)
        assert not (directory / "root.pem").exists()

    fixture = directory / "fixture.pem"
    windows_key_acl.write_owner_only_key(fixture, b"public fixture bytes", 1024)
    assert windows_key_acl.read_owner_only_key(fixture, 1024) == b"public fixture bytes"


def test_windows_keygen_never_overwrites_existing_files_or_sentinels(tmp_path: Path) -> None:
    directory = private_dir(tmp_path / "keys")
    first = channel_keys.generate_role_key("targets", directory)
    key_path = directory / "targets.pem"
    original_hash = hashlib.sha256(key_path.read_bytes()).hexdigest()
    with pytest.raises(ch.PolicyError, match="already exists"):
        channel_keys.generate_role_key("targets", directory)
    assert hashlib.sha256(key_path.read_bytes()).hexdigest() == original_hash
    assert ch.load_signer(key_path).public_key.keyid == first["key_id"]

    marked_dir = private_dir(tmp_path / "marked")
    marker = marked_dir / "root.pem"
    marker.write_bytes(b"task-owned overwrite sentinel")
    marker_hash = hashlib.sha256(marker.read_bytes()).hexdigest()
    with pytest.raises(ch.PolicyError, match="already exists"):
        channel_keys.generate_role_key("root", marked_dir)
    assert hashlib.sha256(marker.read_bytes()).hexdigest() == marker_hash
    assert marker.read_bytes() == b"task-owned overwrite sentinel"


@pytest.mark.parametrize("failure", ["_write_handle", "_flush_handle"])
def test_windows_keygen_failure_removes_only_new_file(tmp_path: Path, monkeypatch, failure: str) -> None:
    directory = private_dir(tmp_path / "keys")
    sentinel = directory / "keep.txt"
    sentinel.write_bytes(b"task-owned unrelated sentinel")
    sentinel_hash = hashlib.sha256(sentinel.read_bytes()).hexdigest()

    def fail(*_args, **_kwargs) -> None:
        raise OSError("synthetic task test failure")

    monkeypatch.setattr(windows_key_acl, failure, fail)
    with pytest.raises(ch.PolicyError, match="could not be created safely"):
        channel_keys.generate_role_key("root", directory)
    assert not (directory / "root.pem").exists()
    assert hashlib.sha256(sentinel.read_bytes()).hexdigest() == sentinel_hash
    assert sentinel.read_bytes() == b"task-owned unrelated sentinel"

    monkeypatch.undo()
    retried = channel_keys.generate_role_key("root", directory)
    assert ch.load_signer(directory / "root.pem").public_key.keyid == retried["key_id"]


def test_windows_keygen_cli_refuses_directory_inside_or_above_git_worktree(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    repo = tmp_path / "source"
    repo.mkdir()
    inside = private_dir(repo / "keys")
    monkeypatch.setattr(cli, "REPO", repo)
    code = cli.main(["channel", "keygen", "--role", "root", "--key-dir", str(inside), "--apply"])
    assert code == 1
    assert "separate from the Git worktree" in capsys.readouterr().err
    assert list(inside.iterdir()) == []

    outer = private_dir(tmp_path / "outer")
    monkeypatch.setattr(cli, "REPO", outer / "nested")
    code = cli.main(["channel", "keygen", "--role", "root", "--key-dir", str(outer), "--apply"])
    assert code == 1
    assert "separate from the Git worktree" in capsys.readouterr().err
    assert not (outer / "root.pem").exists()
