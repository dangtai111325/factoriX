"""Native Windows owner-only ACL tests with task-owned ephemeral key files."""
from __future__ import annotations

import importlib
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
