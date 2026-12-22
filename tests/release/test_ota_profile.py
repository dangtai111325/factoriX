"""Safety and reproducibility of signed online installer channels."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from tools.release import channel, ota_profile


def archive(tmp_path: Path) -> Path:
    bootstrap = Path("apps/bootstrap/src")
    target = tmp_path / bootstrap
    target.mkdir(parents=True)
    for name in ("ota-trust-root.json", "ota-channel.txt"):
        shutil.copyfile(Path(__file__).resolve().parents[2] / bootstrap / name, target / name)
    return target


def test_default_public_root_and_signature(tmp_path):
    target = archive(tmp_path)
    assert ota_profile.prepare_archive(tmp_path, "1.0.0") == "internal"
    channel.require_tuf()
    root = channel.Metadata.from_bytes((target / "ota-trust-root.json").read_bytes())
    root.signed.verify_delegate("root", root.signed_bytes, root.signatures)
    assert set(root.signed.roles) == set(channel.ROLES)
    assert not root.signed.is_expired()


def test_refuse_unexpected_channel_and_untrusted_root(tmp_path):
    target = archive(tmp_path)
    file = target / "ota-trust-root.json"
    with pytest.raises(ValueError, match="prerelease"):
        ota_profile.prepare_archive(tmp_path, "1.0.0", staging_root=file)
    with pytest.raises(ValueError, match="selected channel"):
        ota_profile.prepare_archive(tmp_path, "1.0.0-rc.1", staging_root=file)
    (target / "ota-channel.txt").write_text("other")
    with pytest.raises(ValueError, match="committed release channel"):
        ota_profile.prepare_archive(tmp_path, "1.0.0")


@pytest.mark.parametrize("days", [-1, 1])
def test_staging_profile_requires_current_separate_pin(tmp_path, monkeypatch, days):
    target = archive(tmp_path)
    staging = tmp_path / "staging.json"
    expiry = datetime.now(timezone.utc) + timedelta(days=days)
    data = json.dumps({"signed": {"expires": expiry.isoformat()}}).encode()
    staging.write_bytes(data)
    monkeypatch.setitem(ota_profile.ROOT_SHA256, "staging", hashlib.sha256(data).hexdigest())
    if days < 0:
        with pytest.raises(ValueError, match="expired"):
            ota_profile.prepare_archive(tmp_path, "1.0.0-rc.1", staging_root=staging)
        assert (target / "ota-channel.txt").read_text().strip() == "internal"
        return
    assert ota_profile.prepare_archive(tmp_path, "1.0.0-rc.1", staging_root=staging) == "staging"
    assert (target / "ota-trust-root.json").read_bytes() == data
    assert (target / "ota-channel.txt").read_text().strip() == "staging"


def test_windows_acl_uses_inbox_modules_even_under_pwsh(tmp_path, monkeypatch):
    import subprocess
    from tools.release import windows_key_acl as acl

    shell = tmp_path / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    monkeypatch.setenv("PSMODULEPATH", "incompatible-parent-modules")
    monkeypatch.setattr(acl, "_powershell", lambda: shell)

    def inspect(argv, *, env, **kwargs):
        paths = [value for key, value in env.items() if key.upper() == "PSMODULEPATH"]
        assert paths == [str(shell.parent / "Modules")]
        return subprocess.CompletedProcess(argv, 0, stdout=b"OK\r\n")

    monkeypatch.setattr(acl.subprocess, "run", inspect)
    acl._check_acl(tmp_path, "directory")
