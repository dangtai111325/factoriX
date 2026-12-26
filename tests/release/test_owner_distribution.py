"""Synthetic tests for the Windows-local release-owner launcher and distribution helpers.

No real credentials, keys, uploads or network calls are used.  Keygen/init tests
generate ephemeral task-owned keys under pytest's temporary directory only.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.release import channel as ch  # noqa: E402
from tools.release import github_distribution as dist  # noqa: E402
from tools.release import inventory, manifest, owner, packaging, validation  # noqa: E402

VERSION = "1.0.0-rc.1"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
SERVICES = ("postgres", "rabbitmq", "tdengine")


def test_owner_module_dispatches_build_cli() -> None:
    command = [sys.executable, "-B", "-m", "tools.release.owner", "build"]
    help_result = subprocess.run([*command, "--help"], cwd=ROOT, text=True, capture_output=True, timeout=30)
    assert help_result.returncode == 0, help_result.stderr
    assert "--version" in help_result.stdout and "--ref" in help_result.stdout
    invalid = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=30)
    assert invalid.returncode == 2
    assert "--version" in invalid.stderr


def make_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import subprocess as _sp

        sid = _sp.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True).strip().rsplit(",", 1)[-1].strip().strip('"')
        icacls = shutil.which("icacls")
        assert icacls
        _sp.run([icacls, str(path), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F", "/Q"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    else:
        path.chmod(0o700)
    return path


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
        "images/factorix-images.tar.gz": gzip.compress(b"synthetic image tar fixture"),
        "licenses/THIRD-PARTY-NOTICES.txt": b"notices fixture\n",
        "README.md": b"readme\n",
        "README.html": b"<html></html>\n",
        "RELEASE-NOTES.md": b"release notes fixture\n",
    }


def seed_release_online(
    output_root: Path,
    build_root: Path,
    version: str = VERSION,
    *,
    qualification: dict | None = None,
    source_commit: str = COMMIT,
    add_reports: bool = False,
) -> Path:
    qualified = output_root / "qualified"
    qualified.mkdir(parents=True, exist_ok=True)
    release_dir = qualified / version
    release_dir.mkdir(parents=True, exist_ok=True)
    bundle_root = build_root / version / f"FactoriX-{version}"
    bundle_root.mkdir(parents=True, exist_ok=True)
    files = payload_files()
    for rel, data in files.items():
        target = bundle_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    images = {}
    for service in SERVICES:
        images[service] = {
            "alias": f"factorix-deps/{service}:{version}",
            "image_id": "sha256:" + hashlib.sha256(service.encode()).hexdigest(),
            "manifest_digest": "sha256:" + hashlib.sha256(f"manifest-{version}-{service}".encode()).hexdigest(),
        }
    images["app"] = {
        "alias": f"factorix/appliance:{version}",
        "image_id": "sha256:" + hashlib.sha256(b"app").hexdigest(),
        "manifest_digest": "sha256:" + hashlib.sha256(f"manifest-{version}".encode()).hexdigest(),
    }
    meta = manifest.make_manifest(ROOT, version, source_commit, images, packaging="online")
    manifest.dump(bundle_root / "release/manifest.json", meta)
    lines = sorted(
        f"{packaging.digest(path)}  {path.relative_to(bundle_root).as_posix()}\n"
        for path in bundle_root.rglob("*")
        if path.is_file()
    )
    (bundle_root / packaging.CHECKSUMS).write_text("".join(lines), encoding="utf-8")
    zip_name = f"FactoriX-{version}-linux-amd64-online.zip"
    zip_path = release_dir / zip_name
    packaging.make_zip(bundle_root, zip_path)
    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    entry = {
        "state": "qualified",
        "source_commit": source_commit,
        "sha256": sha,
        "pinned": False,
        "distributed": False,
        "started_at": "2026-12-16T00:00:00+00:00",
        "qualified_at": "2026-12-16T00:00:00+00:00",
        "compatibility": {"minimum_agent": "1.0.0", "minimum_config_schema": 1},
        "platform_qualification": qualification or {"linux": "PASS", "windows": "NOT_RUN"},
    }
    index = inventory.read_index(output_root) if (output_root / "release-index.json").exists() else {"schema_version": 1, "releases": {}}
    index["releases"][version] = entry
    inventory.write_index(output_root, index)
    if add_reports:
        (release_dir / "acceptance-report.json").write_text(json.dumps({"status": "PASS", "gates": [], "version": version, "source_commit": source_commit,
                                                                    "sha256": sha, "zip_bytes": zip_path.stat().st_size}) + "\n", encoding="utf-8")
        (release_dir / "acceptance-report.md").write_text("# synthetic report\n", encoding="utf-8")
    return zip_path


def make_windows_report(zip_path: Path, version: str = VERSION, source_commit: str = COMMIT) -> dict:
    verified = owner._verify_qualified_zip_for_owner(zip_path)
    gates = []
    required_passed = 0
    for gate_id, title, platforms, required in validation.GATE_DEFS:
        in_windows = "windows" in platforms
        status = "PASS" if in_windows else "SKIP"
        if in_windows and required:
            required_passed += 1
        gates.append(
            {
                "id": gate_id,
                "title": title,
                "platforms": list(platforms),
                "required": bool(required and in_windows),
                "contract": [],
                "status": status,
                "detail": "synthetic fixture",
                "evidence": {},
                "duration_s": 0.01,
            }
        )
    return {
        "schema_version": 1,
        "tool": "tools.release.validation",
        "status": "PASS",
        "started_at": "2026-12-16T00:00:00+00:00",
        "finished_at": "2026-12-16T00:10:00+00:00",
        "duration_s": 600.0,
        "platform": {
            "os": "windows",
            "platform": "Windows-10-10.0.26100-SP0",
            "machine": "AMD64",
            "python": "3.12.0",
            "qualification_platform": "windows",
        },
        "package": {
            "path": str(zip_path),
            "sha256": verified.zip_sha256,
            "size_bytes": verified.zip_length,
            "version": version,
            "profile": "online",
            "source_commit": source_commit,
            "alembic_head": verified.manifest.get("alembic_head"),
            "manifest": verified.manifest,
        },
        "environment": {"docker_server": "29.10.1", "docker_compose": "v5.8.1"},
        "platform_qualification": {"linux": "NOT_RUN", "windows": "PASS"},
        "summary": {
            "total": len(gates),
            "passed": sum(1 for gate in gates if gate["status"] == "PASS"),
            "failed": 0,
            "skipped": sum(1 for gate in gates if gate["status"] == "SKIP"),
            "blocked": 0,
            "required": required_passed,
            "required_passed": required_passed,
            "required_unmet": [],
        },
        "gates": gates,
        "instances": [],
        "sentinel": {},
        "sizes": {},
        "digests": {"zip_sha256": verified.zip_sha256, "images": verified.manifest.get("images", {})},
        "footprints": {},
        "stages": [],
        "notes": [],
    }


def fake_proc(args, returncode=0, stdout=b"", stderr=b"") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(list(args), returncode, stdout, stderr)


def manifest_with_config(config_digest: str) -> bytes:
    document = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {
            "mediaType": "application/vnd.oci.image.config.v1+json",
            "digest": config_digest,
            "size": 10,
        },
        "layers": [
            {
                "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                "digest": "sha256:" + hashlib.sha256(b"layer").hexdigest(),
                "size": 10,
            }
        ],
    }
    return json.dumps(document, separators=(",", ":")).encode()


def config_with_labels(version: str, commit: str) -> tuple[dict, bytes]:
    document = {
        "os": "linux",
        "architecture": "amd64",
        "config": {
            "Labels": {
                "com.factorix.product": "FactoriX",
                "org.opencontainers.image.version": version,
                "org.opencontainers.image.revision": commit,
            }
        },
    }
    raw = json.dumps(document, separators=(",", ":")).encode()
    return document, raw


# --------------------------------------------------------------------------- fixed config / validation
def test_fixed_distribution_coordinates_and_input_guards(monkeypatch, tmp_path):
    assert dist.DISTRIBUTION_REPOSITORY == "dangtai111325/factoriX"
    assert dist.SOURCE_REPOSITORY == "dangtai111325/factoriX"
    assert dist.DISTRIBUTION_BRANCH == "iiot-platform"
    assert dist.PACKAGE_STAGING == "ghcr.io/dangtai111325/factorix-appliance-staging"
    assert dist.PACKAGE_INTERNAL == "ghcr.io/dangtai111325/factorix-appliance"
    assert dist.PACKAGE_BY_CHANNEL == {
        "staging": ch.REMOTE_REPOSITORY_STAGING,
        "internal": ch.REMOTE_REPOSITORY_INTERNAL,
    }
    assert dist.scrub_text("token ghp_" + "a" * 30 + " -----BEGIN " "PRIVATE KEY-----x-----END PRIVATE KEY-----").find("ghp_") == -1
    assert "PRIVATE KEY" not in dist.scrub_text(b"-----BEGIN " b"PRIVATE KEY-----abc-----END PRIVATE KEY-----")
    with pytest.raises(dist.DistributionError):
        dist._run(["git", "status\0bad"])
    with pytest.raises(dist.DistributionError):
        dist.validate_channel("stable")
    with pytest.raises(dist.DistributionError):
        dist.validate_version("../1.0.0")
    with pytest.raises(owner.OwnerError):
        owner._validate_remote_output_root("/srv/dangtai/iiot-platform/repo")
    with pytest.raises(owner.OwnerError):
        owner._validate_remote_output_root("/srv/dangtai/iiot-platform/../etc")
    with pytest.raises(owner.OwnerError):
        owner._validate_remote_path("/srv/dangtai/iiot-platform/releases", ["..", "x"])
    with pytest.raises(owner.OwnerError):
        owner.build_installer("1.0.0", ref="main; rm -rf /", state_root=tmp_path / "s", work_root=tmp_path / "w")
    with pytest.raises(owner.OwnerError):
        owner.resolve_paths("demo", state_root=Path("relative"))


def test_approval_phrase_binds_every_candidate_field():
    release = type(
        "R",
        (),
        {
            "version": VERSION,
            "source_commit": COMMIT,
            "artifact_name": "FactoriX-x.zip",
            "length": 12,
            "sha256": "b" * 64,
            "oci_reference": f"factorix/appliance:{VERSION}",
            "oci_manifest_digest": "sha256:" + "c" * 64,
            "oci_config_identity": "sha256:" + "d" * 64,
        },
    )()
    root_info = {"sha256": "a" * 64, "root_keyids": ["kid-root"]}
    binding = owner._approval_binding(release, root_info, "internal")
    phrase = owner._approval_phrase("internal", VERSION, binding)
    assert phrase.startswith(f"PUBLISH INTERNAL {VERSION} ")
    assert len(phrase.rsplit(" ", 1)[-1]) == 64
    for key in ("version", "source_commit", "artifact", "oci", "public_root_sha256", "distribution_repository", "branch", "channel", "package", "visibility"):
        assert key in binding
    release.sha256 = "e" * 64
    changed = owner._approval_binding(release, root_info, "internal")
    assert owner._approval_phrase("internal", VERSION, changed) != phrase
    release.sha256 = "b" * 64
    release.source_commit = "f" * 40
    assert owner._approval_phrase("internal", VERSION, owner._approval_binding(release, root_info, "internal")) != phrase


def test_exact_confirmation_prompt_rejects_wrong_or_empty_input(monkeypatch, capsys):
    binding = {"version": VERSION, "sha": "a" * 64}
    phrase = f"PUBLISH INTERNAL {VERSION} " + "1" * 64
    for bad in ("", "yes", "PUBLISH INTERNAL", phrase[:-1], phrase + " extra"):
        monkeypatch.setattr("builtins.input", lambda bad=bad: bad)
        with pytest.raises(owner.OwnerError):
            owner._prompt_confirmation(phrase, binding)
    monkeypatch.setattr("builtins.input", lambda: phrase)
    owner._prompt_confirmation(phrase, binding)


def test_process_task_approval_argument_has_no_bypass(monkeypatch, tmp_path):
    state, keys, work, _release, calls, _ = _publish_setup(monkeypatch, tmp_path, "demo", windows_pass=True)
    with pytest.raises(owner.OwnerError):
        owner.publish_release("demo", VERSION, approval="", key_dir=keys, state_root=state, work_root=work)
    assert calls == []
    with pytest.raises(owner.OwnerError):
        owner.publish_release("demo", VERSION, approval="YES", key_dir=keys, state_root=state, work_root=work)
    assert calls == []
    # Compute the exact phrase from a preview run by capturing stderr, then approve it.
    from tools.release import channel_publish

    captured = {}

    def fake_confirm(phrase, binding):
        captured["phrase"] = phrase
        raise owner.OwnerError("preview only")

    monkeypatch.setattr(owner, "_prompt_confirmation", fake_confirm)
    with pytest.raises(owner.OwnerError):
        owner.publish_release("demo", VERSION, approval="wrong", key_dir=keys, state_root=state, work_root=work)
    # Approval mismatch uses stderr directly; derive phrase from _approval_phrase using the fake candidate.
    release = channel_publish.load_qualified_release(None, None, platform="linux/amd64")
    binding = owner._approval_binding(release, owner._root_info(None), "internal")
    phrase = owner._approval_phrase("internal", VERSION, binding)
    result = owner.publish_release("demo", VERSION, approval=phrase, key_dir=keys, state_root=state, work_root=work)
    assert result["status"] == "published"
    assert any(item[0] == "push_image" for item in calls)


# --------------------------------------------------------------------------- GitHub preflight / release / Pages
def test_preflight_distribution_ok_blockers_and_unavailable(monkeypatch):
    responses = {
        "user": {"login": "dangtai111325"},
        "repos/dangtai111325/factoriX": {
            "full_name": "dangtai111325/factoriX", "private": False,
            "default_branch": "iiot-platform", "permissions": {"push": True},
        },
        "repos/dangtai111325/factoriX/git/ref/heads/iiot-platform": {
            "object": {"sha": "a" * 40}
        },
        "repos/dangtai111325/factoriX/pages": {
            "build_type": "workflow",
            "html_url": dist.PAGES_URL.rstrip("/"),
            "status": "built",
        },
        "user/packages/container/factorix-appliance-staging": {"visibility": "private", "owner": {"login": "dangtai111325"}},
        "user/packages/container/factorix-appliance": {"visibility": "private", "owner": {"login": "dangtai111325"}},
    }

    def fake_gh(endpoint, *, allow_404=False):
        endpoint = endpoint.removeprefix("--header Accept: application/vnd.github+json ")
        if endpoint in responses:
            return responses[endpoint]
        if allow_404:
            return None
        raise AssertionError(endpoint)

    monkeypatch.setattr(dist, "_gh_api_json", fake_gh)
    result = dist.preflight_distribution()
    assert result["ok"] is True and result["status"] == "ok"
    assert result["checks"]["branch"]["sha"] == "a" * 40
    dist.require_internal_publish_ready(result)

    bad = json.loads(json.dumps(responses))
    bad["repos/dangtai111325/factoriX"]["private"] = True
    bad["user/packages/container/factorix-appliance-staging"]["visibility"] = "public"
    bad["repos/dangtai111325/factoriX/pages"]["build_type"] = "legacy"
    monkeypatch.setattr(dist, "_gh_api_json", lambda endpoint, allow_404=False: bad.get(endpoint) if endpoint in bad else (None if allow_404 else None))
    blocked = dist.preflight_distribution()
    assert blocked["ok"] is False
    assert {"distribution_repo_not_public", "staging_package_not_private", "pages_source_mismatch"}.issubset(set(blocked["blockers"]))
    with pytest.raises(dist.DistributionBlocked):
        dist.require_internal_publish_ready(blocked)

    monkeypatch.setattr(dist, "_gh_api_json", lambda endpoint, allow_404=False: (_ for _ in ()).throw(dist.DistributionUnavailable("gh CLI is not authenticated")))
    unavailable = dist.preflight_distribution()
    assert unavailable["ok"] is None and unavailable["status"] == "unavailable"

    pages_missing = {key: value for key, value in responses.items() if not key.endswith("/pages")}
    monkeypatch.setattr(dist, "_gh_api_json", lambda endpoint, allow_404=False: pages_missing.get(endpoint) if endpoint in pages_missing else None)
    result2 = dist.preflight_distribution()
    assert result2["checks"]["pages"]["configured"] is False
    with pytest.raises(dist.DistributionBlocked):
        dist.require_internal_publish_ready(result2)


def test_run_uses_argument_vector_and_never_token_flags(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return fake_proc(argv, 0, b"", b"")

    monkeypatch.setattr(dist, "_run", fake_run)
    monkeypatch.setattr(dist, "_require_tool", lambda name: name)
    dist._gh_api_text("user/packages/container/factorix-appliance", method="PATCH", fields={"visibility": "public"})
    argv, kwargs = calls[-1]
    assert argv[:4] == ["gh", "api", "--method", "PATCH"]
    assert all("ghp_" not in item and "--token" not in item for item in argv)
    assert kwargs["timeout"] == 60


def test_ensure_github_release_create_idempotent_and_conflict(monkeypatch, tmp_path):
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    zip_path = assets_dir / f"FactoriX-{VERSION}-linux-amd64-online.zip"
    zip_path.write_bytes(b"zip bytes")
    sidecar = assets_dir / (zip_path.name + ".sha256")
    sidecar.write_text(hashlib.sha256(b"zip bytes").hexdigest() + f"  {zip_path.name}\n", encoding="ascii")
    notes = assets_dir / f"FactoriX-{VERSION}-RELEASE-NOTES.md"
    notes.write_text("Internal Demo / prerelease notes\n", encoding="utf-8")
    notices = assets_dir / f"FactoriX-{VERSION}-THIRD-PARTY-NOTICES.txt"
    notices.write_text("notices\n", encoding="utf-8")
    expected = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (zip_path, sidecar, notes, notices)}
    state = {"release": None, "calls": []}

    def fake_run(argv, **kwargs):
        state["calls"].append(list(argv))
        if argv[:2] == ["gh", "api"]:
            tag = f"v{VERSION}"
            if state["release"] is None:
                return fake_proc(argv, 1, b"", b"gh: Not Found (HTTP 404)")
            return fake_proc(argv, 0, json.dumps(state["release"]).encode(), b"")
        if argv[:3] == ["gh", "release", "create"]:
            tag = argv[3]
            asset_names = [Path(item).name for item in argv[4:] if item.endswith(".zip") or item.endswith(".sha256") or item.endswith(".md") or item.endswith(".txt")]
            release_assets = []
            for name in asset_names:
                release_assets.append(
                    {
                        "name": name,
                        "browser_download_url": f"https://github.com/{dist.DISTRIBUTION_REPOSITORY}/releases/download/{tag}/{name}",
                    }
                )
            body = Path(argv[argv.index("--notes-file") + 1]).read_text(encoding="utf-8")
            state["release"] = {
                "tag_name": tag,
                "prerelease": True,
                "draft": False,
                "body": body,
                "html_url": f"https://github.com/{dist.DISTRIBUTION_REPOSITORY}/releases/tag/{tag}",
                "assets": release_assets,
            }
            return fake_proc(argv, 0, b"", b"")
        if argv[:3] == ["gh", "release", "upload"]:
            return fake_proc(argv, 0, b"", b"")
        raise AssertionError(argv)

    def fake_download(url, *, timeout=180):
        name = url.rsplit("/", 1)[-1]
        for path in (zip_path, sidecar, notes, notices):
            if path.name == name:
                return 200, path.stat().st_size, expected[name]
        return 404, 0, ""

    monkeypatch.setattr(dist, "_run", fake_run)
    monkeypatch.setattr(dist, "_require_tool", lambda name: "gh")
    monkeypatch.setattr(dist, "_http_download_sha256", fake_download)
    created = dist.ensure_github_release(
        VERSION,
        source_commit=COMMIT,
        notes_path=notes,
        asset_paths=[zip_path, sidecar, notes, notices],
        notes_text=notes.read_text(encoding="utf-8"),
    )
    assert created["status"] == "created" and created["prerelease"] is True
    create_call = next(call for call in state["calls"] if call[:3] == ["gh", "release", "create"])
    assert "--prerelease" in create_call and "--target" in create_call
    assert create_call[create_call.index("--repo") + 1] == dist.DISTRIBUTION_REPOSITORY
    assert create_call[create_call.index("--target") + 1] == COMMIT
    assert dist.DISTRIBUTION_BRANCH not in create_call
    assert not any("ghp_" in token or "token" in token.lower() for token in create_call)
    created_unchanged = dist.ensure_github_release(
        VERSION,
        source_commit=COMMIT,
        notes_path=notes,
        asset_paths=[zip_path, sidecar, notes, notices],
        notes_text=notes.read_text(encoding="utf-8"),
    )
    assert created_unchanged["status"] == "unchanged"
    assert sum(1 for call in state["calls"] if call[:3] == ["gh", "release", "create"]) == 1

    # Existing asset with different bytes is never overwritten.
    monkeypatch.setattr(dist, "_http_download_sha256", lambda url, timeout=180: (200, 1, "0" * 64))
    with pytest.raises(dist.DistributionBlocked):
        dist.ensure_github_release(
            VERSION,
            source_commit=COMMIT,
            notes_path=notes,
            asset_paths=[zip_path, sidecar, notes, notices],
            notes_text=notes.read_text(encoding="utf-8"),
        )
    monkeypatch.setattr(dist, "_http_download_sha256", fake_download)
    state["release"]["prerelease"] = False
    with pytest.raises(dist.DistributionBlocked):
        dist.ensure_github_release(
            VERSION,
            source_commit=COMMIT,
            notes_path=notes,
            asset_paths=[zip_path, sidecar, notes, notices],
            notes_text=notes.read_text(encoding="utf-8"),
        )


def make_export(root: Path, channel: str = "internal") -> Path:
    export = root / "export"
    base = export / "ota" / channel
    (base / "metadata").mkdir(parents=True)
    (base / "metadata" / "1.targets.json").write_text('{"signed":{"version":1,"targets":{}}}', encoding="utf-8")
    (base / "metadata" / "1.snapshot.json").write_text('{"signed":{"version":1,"meta":{}}}', encoding="utf-8")
    (base / "metadata" / "root.json").write_text('{"signed":{"version":1,"roles":{}}}', encoding="utf-8")
    (base / "metadata" / "timestamp.json").write_text('{"signed":{"version":2,"meta":{"snapshot.json":{"version":1}}}}', encoding="utf-8")
    return export


def test_pages_publish_orders_immutable_before_timestamp_and_refuses_conflicts(monkeypatch, tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git is required")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    export = make_export(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    waits = []

    def fake_wait(pages_url, rel, sha, *, attempts, delay):
        waits.append(rel)
        if rel.endswith("1.targets.json"):
            raise dist.DistributionBlocked("immutable not visible yet")
        return pages_url.rstrip("/") + "/" + rel

    monkeypatch.setattr(dist, "_wait_public_file", fake_wait)
    with pytest.raises(dist.DistributionBlocked):
        dist.publish_pages_directory(
            "internal",
            export,
            work_dir=work,
            version=VERSION,
            remote_url=str(bare),
            retry_attempts=1,
            retry_delay=0,
        )
    # Immutable files were pushed, but timestamp was NOT pushed because access failed first.
    show_timestamp = subprocess.run(
        ["git", "--git-dir", str(bare), "show", "refs/tags/ota-pages-2-files:ota/internal/metadata/timestamp.json"],
        capture_output=True,
    )
    assert show_timestamp.returncode != 0
    show_root = subprocess.run(
        ["git", "--git-dir", str(bare), "show", "refs/tags/ota-pages-2-files:ota/internal/metadata/root.json"],
        capture_output=True,
    )
    assert show_root.returncode == 0
    assert "1.targets.json" in waits[0] or any("targets" in item for item in waits)

    waits.clear()
    monkeypatch.setattr(dist, "_wait_public_file", lambda pages_url, rel, sha, *, attempts, delay: (waits.append(rel) or pages_url.rstrip("/") + "/" + rel))
    result = dist.publish_pages_directory(
        "internal",
        export,
        work_dir=work,
        version=VERSION,
        remote_url=str(bare),
        retry_attempts=1,
        retry_delay=0,
    )
    assert result["status"] == "published"
    assert waits[-1].endswith("timestamp.json")
    assert all("timestamp.json" not in item for item in waits[:-1])
    show_timestamp = subprocess.run(
        ["git", "--git-dir", str(bare), "show", "refs/tags/ota-pages-2-timestamp:ota/internal/metadata/timestamp.json"],
        capture_output=True,
    )
    assert show_timestamp.returncode == 0
    assert b"timestamp" not in b"" and json.loads(show_timestamp.stdout)["signed"]["version"] == 2

    # Metadata publication must never create or update a product branch.
    branches = subprocess.check_output(["git", "--git-dir", str(bare), "branch", "--list"])
    assert not branches.strip()
    repeat = dist.publish_pages_directory("internal", export, work_dir=work, remote_url=str(bare))
    assert repeat["status"] == "unchanged"
    timestamp = export / "ota/internal/metadata/timestamp.json"
    original = timestamp.read_bytes()
    timestamp.write_bytes(original.replace(b'"version":2', b'"version":1'))
    with pytest.raises(dist.DistributionBlocked, match="stale"):
        dist.publish_pages_directory("internal", export, work_dir=work, remote_url=str(bare))
    timestamp.write_bytes(original)

    # Immutable conflict on an already-published file is refused.
    bad_export = tmp_path / "export-bad"
    shutil.copytree(export, bad_export)
    (bad_export / "ota/internal/metadata/root.json").write_text('{"signed":{"version":99,"roles":{}}}', encoding="utf-8")
    with pytest.raises(dist.DistributionBlocked):
        dist.publish_pages_directory(
            "internal",
            bad_export,
            work_dir=work,
            version=VERSION,
            remote_url=str(bare),
            retry_attempts=1,
            retry_delay=0,
        )

    with pytest.raises(dist.DistributionBlocked):
        dist.collect_safe_public_export(export, "staging")
    with pytest.raises(dist.DistributionBlocked):
        dist.publish_pages_directory("staging", export, work_dir=work, remote_url=str(bare))

    secret_export = tmp_path / "export-secret"
    shutil.copytree(export, secret_export)
    (secret_export / "ota/internal/metadata/root.pem").write_text("not a key", encoding="utf-8")
    with pytest.raises(dist.DistributionBlocked):
        dist.collect_safe_public_export(secret_export, "internal")
    leak_export = tmp_path / "export-leak"
    shutil.copytree(export, leak_export)
    (leak_export / "ota/internal/metadata/root.json").write_text("-----BEGIN " "PRIVATE KEY-----", encoding="utf-8")
    with pytest.raises(dist.DistributionBlocked):
        dist.scan_export_for_transfer(leak_export, "internal")


def test_anonymous_ghcr_public_private_and_label_checks(monkeypatch):
    config_doc, config_raw = config_with_labels(VERSION, COMMIT)
    config_digest = "sha256:" + hashlib.sha256(config_raw).hexdigest()
    manifest_raw = manifest_with_config(config_digest)
    manifest_digest = "sha256:" + hashlib.sha256(manifest_raw).hexdigest()
    repo_path = "dangtai111325/factorix-appliance"

    def fake_http(url, *, method="GET", headers=None, timeout=30, max_bytes=2 * 1024 * 1024):
        if url.startswith("https://ghcr.io/token?"):
            return 200, {}, json.dumps({"token": "anon-token"}).encode()
        if url.endswith(f"/v2/{repo_path}/manifests/{manifest_digest}"):
            return 200, {}, manifest_raw
        if url.endswith(f"/v2/{repo_path}/blobs/{config_digest}"):
            return 200, {}, config_raw
        return 404, {}, b""

    monkeypatch.setattr(dist, "_http_request", fake_http)
    public = dist.verify_anonymous_ghcr_access(
        "internal",
        manifest_digest,
        expected_config_digest=config_digest,
        version=VERSION,
        source_commit=COMMIT,
        expect_public=True,
    )
    assert public["anonymous_manifest_access"] is True

    monkeypatch.setattr(dist, "_http_request", lambda url, **kwargs: (401, {}, b"") if "token" in url else (401, {}, b""))
    private_ok = dist.verify_anonymous_ghcr_access(
        "staging",
        manifest_digest,
        expected_config_digest=config_digest,
        version=VERSION,
        source_commit=COMMIT,
        expect_public=False,
    )
    assert private_ok["private"] is True
    with pytest.raises(dist.DistributionBlocked):
        dist.verify_anonymous_ghcr_access(
            "internal",
            manifest_digest,
            expected_config_digest=config_digest,
            version=VERSION,
            source_commit=COMMIT,
            expect_public=True,
        )
    bad_doc = json.loads(config_raw)
    bad_doc["config"]["Labels"]["org.opencontainers.image.version"] = "9.9.9"
    bad_raw = json.dumps(bad_doc, separators=(",", ":")).encode()
    bad_digest = "sha256:" + hashlib.sha256(bad_raw).hexdigest()
    monkeypatch.setattr(
        dist,
        "_http_request",
        lambda url, **kwargs: (200, {}, json.dumps({"token": "t"}).encode()) if url.startswith("https://ghcr.io/token?") else ((200, {}, bad_raw) if "/blobs/" in url else (200, {}, manifest_raw)),
    )
    with pytest.raises(dist.DistributionBlocked):
        dist.verify_anonymous_ghcr_access(
            "internal",
            manifest_digest,
            expected_config_digest=config_digest,
            version=VERSION,
            source_commit=COMMIT,
            expect_public=True,
        )


def test_push_image_refuses_existing_tag_with_different_config(monkeypatch, tmp_path):
    tar = tmp_path / "image.tar"
    tar.write_bytes(b"tar")
    config_doc, config_raw = config_with_labels(VERSION, COMMIT)
    expected_config = "sha256:" + hashlib.sha256(config_raw).hexdigest()
    other_config = "sha256:" + "0" * 64
    manifest = manifest_with_config(other_config)
    monkeypatch.setattr(dist, "get_remote_manifest", lambda repo, ref: (manifest, "sha256:" + hashlib.sha256(manifest).hexdigest()))
    called = []
    monkeypatch.setattr(dist, "_run", lambda argv, **kwargs: called.append(argv))
    with pytest.raises(dist.DistributionBlocked):
        dist.push_image_archive("internal", VERSION, tar, expected_config_digest=expected_config, source_commit=COMMIT)
    assert called == []

    manifest = manifest_with_config(expected_config)
    other_labels = json.loads(config_raw)
    other_labels["config"]["Labels"]["com.factorix.product"] = "Other"
    other_raw = json.dumps(other_labels, separators=(",", ":")).encode()
    other_config = "sha256:" + hashlib.sha256(other_raw).hexdigest()
    other_manifest = manifest_with_config(other_config)
    monkeypatch.setattr(dist, "_regctl_run", lambda args, **kwargs: fake_proc(args, 0, other_raw, b""))
    with pytest.raises(dist.DistributionBlocked):
        dist.verify_remote_manifest_identity(
            dist.PACKAGE_INTERNAL,
            other_manifest,
            expected_config_digest=other_config,
            version=VERSION,
            source_commit=COMMIT,
        )


# --------------------------------------------------------------------------- init / key layout
def test_init_signing_idempotent_profiles_and_fail_closed(monkeypatch, tmp_path):
    # Avoid network/gh in unit test; real keygen/init CLI runs locally with ephemeral keys.
    monkeypatch.setattr(dist, "preflight_distribution", lambda: {"status": "unavailable", "ok": None, "reason": "synthetic", "blockers": [], "warnings": [], "checks": {}})
    state = make_private_dir(tmp_path / "FactoriXRelease")
    work = tmp_path / "FactoriXRelease-work"
    demo_keys = make_private_dir(tmp_path / "release_key")
    staging_keys_dir = tmp_path / "staging-root"  # separate tmp repo root for staging-only test

    first = owner.init_signing("demo", key_dir=demo_keys, state_root=state, work_root=work)
    assert first["status"] == "initialized"
    assert [role["status"] for role in first["roles"]] == ["generated"] * 4
    assert first["private_key_exported"] is False
    root_file = state / "internal" / "metadata" / "root.json"
    root_bytes = root_file.read_bytes()
    assert first["public_root"]["sha256"] == hashlib.sha256(root_bytes).hexdigest()
    assert Path(first["public_root"]["path"]).read_bytes() == root_bytes
    assert "PRIVATE KEY" not in json.dumps(first)
    assert (demo_keys / "root.pem").exists() and (demo_keys / "timestamp.pem").exists()
    assert (work / "receipts" / "init-signing.json").exists()
    key_bytes = {role: (demo_keys / f"{role}.pem").read_bytes() for role in owner.ROLES}

    second = owner.init_signing("demo", key_dir=demo_keys, state_root=state, work_root=work)
    assert second["status"] == "reused"
    assert [role["status"] for role in second["roles"]] == ["existing"] * 4
    assert second["public_root"]["sha256"] == first["public_root"]["sha256"]
    for role in owner.ROLES:
        assert (demo_keys / f"{role}.pem").read_bytes() == key_bytes[role]

    # Staging profile uses its own keys under state_root/staging-keys.
    staging_keys = make_private_dir(state / "staging-keys")
    staging = owner.init_signing("staging", state_root=state, work_root=work)
    assert staging["status"] == "initialized" and staging["channel"] == "staging"
    assert (staging_keys / "root.pem").exists()
    assert staging["public_root"]["sha256"] != first["public_root"]["sha256"]

    # Trusted key missing after initialization must not be regenerated.
    (demo_keys / "root.pem").unlink()
    with pytest.raises(owner.OwnerError):
        owner.init_signing("demo", key_dir=demo_keys, state_root=state, work_root=work)
    assert not (demo_keys / "root.pem").exists()
    (demo_keys / "root.pem").write_bytes(key_bytes["root"])

    # Unexpected entries in the key directory are refused without writing.
    (demo_keys / "unexpected.txt").write_text("sentinel", encoding="utf-8")
    with pytest.raises(owner.OwnerError):
        owner.init_signing("demo", key_dir=demo_keys, state_root=state, work_root=work)
    (demo_keys / "unexpected.txt").unlink()

    # Reusing the demo key set for staging is refused before creating staging metadata.
    sep_state = make_private_dir(tmp_path / "sep-state")
    sep_keys = make_private_dir(tmp_path / "sep-keys")
    owner.init_signing("demo", key_dir=sep_keys, state_root=sep_state, work_root=tmp_path / "sep-work")
    with pytest.raises(owner.OwnerError):
        owner.init_signing("staging", key_dir=sep_keys, state_root=sep_state, work_root=tmp_path / "sep-work")
    assert not (sep_state / "staging").exists()

    # Partial singleton key set before any metadata is safely completed without overwrite.
    partial_state = make_private_dir(tmp_path / "partial-state")
    partial_keys = make_private_dir(tmp_path / "partial-keys")
    owner._run_local_cli(["channel", "keygen", "--role", "root", "--key-dir", str(partial_keys), "--apply"])
    existing_root = (partial_keys / "root.pem").read_bytes()
    partial = owner.init_signing("demo", key_dir=partial_keys, state_root=partial_state, work_root=tmp_path / "partial-work")
    assert partial["status"] == "initialized"
    assert (partial_keys / "root.pem").read_bytes() == existing_root
    assert partial["roles"][0]["status"] == "existing"
    assert [row["status"] for row in partial["roles"][1:]] == ["generated"] * 3


# --------------------------------------------------------------------------- build / transfer
@pytest.mark.parametrize("rebuild", [False, True])
def test_build_installer_via_ssh_transfers_verified_evidence_and_is_retry_safe(monkeypatch, tmp_path, rebuild):
    remote_tree = tmp_path / "remote"
    zip_path = seed_release_online(remote_tree, tmp_path / "remote-build", VERSION, qualification={"linux": "PASS", "windows": "NOT_RUN"}, add_reports=True)
    remote_index = inventory.read_index(remote_tree)
    sha = remote_index["releases"][VERSION]["sha256"]
    remote_zip = f"/srv/dangtai/iiot-platform/releases/qualified/{VERSION}/{zip_path.name}"
    state = tmp_path / "state"
    work = tmp_path / "work"
    build_calls = []
    export = tmp_path / "desktop-releases"
    remote_root = "/srv/dangtai/iiot-platform/releases"
    index_state = {"index": {"schema_version": 1, "releases": {}}}

    prior_sha = "1" * 64
    build_id = "2" * 32
    if rebuild:
        index_state["index"]["releases"][VERSION] = {"state": "qualified", "sha256": prior_sha, "source_commit": "e" * 40}
        remote_index["releases"][VERSION].update(build_id=build_id, supersedes_sha256=prior_sha)
        report = zip_path.parent / "acceptance-report.json"
        data = json.loads(report.read_text())
        report.write_text(json.dumps({**data, "build_id": build_id}))

    def fake_channel_index(root):
        assert root == remote_root
        return json.loads(json.dumps(index_state["index"]))

    def fake_scp(remote_path, local_path, *, timeout=None):
        assert remote_path.startswith(remote_root + "/")
        src = remote_tree / remote_path[len(remote_root) + 1 :]
        assert src.is_file(), src
        shutil.copyfile(src, local_path)

    def fake_remote_python_cli(args, *, timeout=None, stdout_path=None, stderr_path=None):
        build_calls.append(list(args))
        if stdout_path is not None:
            result = {
                "state": "qualified",
                "zip": remote_zip,
                "sha256": sha,
                "qualification": {"linux": "PASS", "windows": "NOT_RUN"},
            }
            if rebuild:
                result["build_id"] = build_id
            stdout_path.write_text(json.dumps(result), encoding="utf-8")
            stderr_path.write_text("build log line\n", encoding="utf-8")
            index_state["index"] = remote_index
            return {"returncode": 0, "stdout": None, "stderr": None}
        raise AssertionError(args)

    monkeypatch.setattr(owner, "_remote_release_index", fake_channel_index)
    monkeypatch.setattr(owner, "_scp_from_vps", fake_scp)
    monkeypatch.setattr(owner, "_remote_python_cli", fake_remote_python_cli)
    result = owner.build_installer(VERSION, ref=COMMIT, state_root=state, work_root=work, remote_root=remote_root, export_dir=export,
                                   rebuild_from_sha256=prior_sha if rebuild else None)
    if rebuild:
        assert result["build_id"] == build_id
        assert build_calls[0][-2:] == ["--rebuild-from-sha256", prior_sha]
        assert build_id in Path(result["local_zip"]).parts
    assert result["status"] == "built"
    assert result["source_commit"] == COMMIT and result["zip_sha256"] == sha
    assert result["qualification"] == {"linux": "PASS", "windows": "NOT_RUN"}
    assert Path(result["local_zip"]).is_file()
    assert hashlib.sha256(Path(result["local_zip"]).read_bytes()).hexdigest() == sha
    assert Path(result["receipt"]).is_file()
    assert not state.exists()  # No signing state is required for Build Installer.
    assert result["resolved_ref"] == COMMIT
    for platform in ("linux", "windows"):
        alias = Path(result["exports"][platform])
        assert alias.parent == export and alias.name.endswith(f"-{platform}-x64.zip")
        assert packaging.verify(alias)["source_commit"] == COMMIT
        assert packaging.digest(alias) == sha
        assert alias.with_suffix(".zip.sha256").read_text() == f"{sha}  {alias.name}\n"
    build = json.loads(next(export.glob("*-build.json")).read_text())
    assert build["alembic_head"] == manifest.alembic_head(ROOT)
    assert build["manifest_sha256"] == owner._verify_qualified_zip_for_owner(zip_path).manifest_sha256
    assert len(list(export.iterdir())) == 6
    assert build_calls and build_calls[0][:3] == ["build", "--ref", COMMIT]
    assert "--output-root" in build_calls[0] and remote_root in build_calls[0]
    assert "PRIVATE KEY" not in json.dumps(result)

    # Retry with existing version at same remote HEAD does not rebuild and reuses evidence.
    monkeypatch.setattr(owner, "_remote_head_sha", lambda: COMMIT)
    retry = owner.build_installer(VERSION, ref="HEAD", state_root=state, work_root=work, remote_root=remote_root, export_dir=export)
    assert retry["status"] == "transferred_existing"
    assert len(build_calls) == 1
    assert retry["exports"] == result["exports"]
    linux = Path(result["exports"]["linux"])
    linux.write_bytes(b"existing different payload")
    with pytest.raises(owner.OwnerError, match="conflicts with an existing file"):
        owner.build_installer(VERSION, ref=COMMIT, state_root=state, work_root=work,
                              remote_root=remote_root, export_dir=export)
    assert linux.read_bytes() == b"existing different payload"
    failure, = (work / "logs").glob("*.transfer-error.json")
    detail = json.loads(failure.read_text(encoding="utf-8"))
    assert detail["source_commit"] == COMMIT and detail["version"] == VERSION
    assert "conflicts with an existing file" in detail["error"]
    # Existing version from a different SHA is refused.
    with pytest.raises(owner.OwnerError):
        owner.build_installer(VERSION, ref="f" * 40, state_root=state, work_root=work, remote_root=remote_root, export_dir=export)

    # A mismatched remote ZIP hash is not accepted/overwritten locally.
    bad_tree = tmp_path / "bad-remote"
    bad_state = make_private_dir(tmp_path / "bad-state")
    bad_zip = seed_release_online(bad_tree, tmp_path / "bad-build", VERSION, add_reports=True)
    bad_index = inventory.read_index(bad_tree)
    bad_zip.write_bytes(bad_zip.read_bytes() + b"tamper")
    index_state["index"] = bad_index
    monkeypatch.setattr(owner, "_remote_release_index", lambda root: json.loads(json.dumps(index_state["index"])))
    def fake_scp_bad(remote_path, local_path, *, timeout=None):
        src = bad_tree / remote_path[len(remote_root) + 1 :]
        shutil.copyfile(src, local_path)
    monkeypatch.setattr(owner, "_scp_from_vps", fake_scp_bad)
    with pytest.raises(owner.OwnerError):
        owner.build_installer(VERSION, ref=COMMIT, state_root=bad_state, work_root=tmp_path / "bad-work", remote_root=remote_root, export_dir=export)


# --------------------------------------------------------------------------- Windows receipt verification/import
def test_validate_windows_report_requires_real_pass_and_all_gates(tmp_path):
    zip_path = seed_release_online(tmp_path / "rel", tmp_path / "build", VERSION, add_reports=True)
    report = make_windows_report(zip_path)
    summary = owner.validate_windows_acceptance_report(
        report,
        version=VERSION,
        zip_sha256=report["package"]["sha256"],
        source_commit=COMMIT,
        manifest=report["package"]["manifest"],
        zip_name=zip_path.name,
        zip_size=zip_path.stat().st_size,
    )
    assert summary["required_windows_gates"] > 10

    mutations = [
        lambda r: r.update({"status": "INCOMPLETE"}),
        lambda r: r["platform"].update({"os": "linux"}),
        lambda r: r["platform_qualification"].update({"linux": "PASS"}),
        lambda r: r["platform_qualification"].update({"windows": "NOT_RUN"}),
        lambda r: r["package"].update({"sha256": "0" * 64}),
        lambda r: r["package"].update({"source_commit": "f" * 40}),
        lambda r: r["package"].update({"profile": "offline"}),
        lambda r: r["package"].update({"path": "C:\\tmp\\Other.zip"}),
        lambda r: r["package"]["manifest"].update({"version": "9.9.9"}),
        lambda r: r["summary"].update({"failed": 1}),
    ]
    for mutate in mutations:
        bad = json.loads(json.dumps(report))
        mutate(bad)
        with pytest.raises(owner.OwnerError):
            owner.validate_windows_acceptance_report(
                bad,
                version=VERSION,
                zip_sha256=report["package"]["sha256"],
                source_commit=COMMIT,
                manifest=report["package"]["manifest"],
                zip_name=zip_path.name,
                zip_size=zip_path.stat().st_size,
            )
    missing_gate = json.loads(json.dumps(report))
    missing_gate["gates"] = [gate for gate in missing_gate["gates"] if gate["id"] != "EDG-13"]
    with pytest.raises(owner.OwnerError):
        owner.validate_windows_acceptance_report(
            missing_gate,
            version=VERSION,
            zip_sha256=report["package"]["sha256"],
            source_commit=COMMIT,
            manifest=report["package"]["manifest"],
        )
    failed_gate = json.loads(json.dumps(report))
    for gate in failed_gate["gates"]:
        if gate["id"] == "EDG-13":
            gate["status"] = "FAIL"
    with pytest.raises(owner.OwnerError):
        owner.validate_windows_acceptance_report(
            failed_gate,
            version=VERSION,
            zip_sha256=report["package"]["sha256"],
            source_commit=COMMIT,
            manifest=report["package"]["manifest"],
        )


@contextmanager
def _null_lock(root):
    yield


def test_remote_record_windows_evidence_only_after_verified_report(monkeypatch, tmp_path):
    monkeypatch.setattr(inventory, "locked", _null_lock)
    output = tmp_path / "releases"
    zip_path = seed_release_online(output, tmp_path / "build", VERSION, qualification={"linux": "PASS", "windows": "NOT_RUN"}, add_reports=True)
    index = inventory.read_index(output)
    entry = index["releases"][VERSION]
    report = make_windows_report(zip_path)
    root_sha = "a" * 64
    envelope = {
        "schema_version": 1,
        "kind": "factorix-windows-acceptance-evidence",
        "version": VERSION,
        "source_commit": COMMIT,
        "zip_sha256": entry["sha256"],
        "public_root": {"profile": "demo", "channel": "internal", "sha256": root_sha, "root_keyids": ["kid"]},
        "report": report,
    }
    raw = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
    result = owner._record_windows_evidence_remote(output, VERSION, entry["sha256"], COMMIT, raw)
    assert result["status"] == "recorded"
    updated = inventory.read_index(output)["releases"][VERSION]
    assert updated["platform_qualification"] == {"linux": "PASS", "windows": "PASS"}
    assert updated["windows_qualification"]["public_root_sha256"] == root_sha
    assert updated["windows_qualification"]["report_sha256"] == hashlib.sha256(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert Path(result["evidence_path"]).is_file()
    again = owner._record_windows_evidence_remote(output, VERSION, entry["sha256"], COMMIT, raw)
    assert again["status"] == "unchanged"

    # Bad report never swaps NOT_RUN to PASS.
    bad_envelope = json.loads(json.dumps(envelope))
    bad_envelope["report"]["status"] = "FAIL"
    bad = json.dumps(bad_envelope, sort_keys=True).encode()
    with pytest.raises(owner.OwnerError):
        owner._record_windows_evidence_remote(output, VERSION, entry["sha256"], COMMIT, bad)
    assert inventory.read_index(output)["releases"][VERSION]["platform_qualification"]["windows"] == "PASS"  # previous genuine import remains

    # Linux PASS cannot be manufactured or bypassed by Windows-only evidence.
    output2 = tmp_path / "releases2"
    zip2 = seed_release_online(output2, tmp_path / "build2", VERSION, qualification={"linux": "NOT_RUN", "windows": "NOT_RUN"}, add_reports=True)
    entry2 = inventory.read_index(output2)["releases"][VERSION]
    env2 = json.loads(json.dumps(envelope))
    env2["zip_sha256"] = entry2["sha256"]
    env2["report"] = make_windows_report(zip2)
    with pytest.raises(owner.OwnerError):
        owner._record_windows_evidence_remote(output2, VERSION, entry2["sha256"], COMMIT, json.dumps(env2).encode())
    assert inventory.read_index(output2)["releases"][VERSION]["platform_qualification"] == {"linux": "NOT_RUN", "windows": "NOT_RUN"}


def test_import_windows_evidence_local_verifies_and_forwards_envelope(monkeypatch, tmp_path):
    state = make_private_dir(tmp_path / "state")
    work = tmp_path / "work"
    keys = make_private_dir(tmp_path / "keys")
    zip_path = seed_release_online(tmp_path / "remote", tmp_path / "build", VERSION, qualification={"linux": "PASS", "windows": "NOT_RUN"}, add_reports=True)
    entry = inventory.read_index(tmp_path / "remote")["releases"][VERSION]
    report = make_windows_report(zip_path)
    report_path = tmp_path / "windows-report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    mirror_entry = dict(entry)
    root_info = {"bytes": b"root", "sha256": "a" * 64, "root_keyids": ["kid"], "role_keyids": {role: ["kid"] for role in owner.ROLES}}
    captured = {}

    def fake_sync(output_root, version, paths):
        return {
            "entry": mirror_entry,
            "source_commit": COMMIT,
            "sha256": entry["sha256"],
            "zip_path": zip_path,
            "downloads": [],
        }

    def fake_exec(argv, *, cwd=None, input_bytes=None, timeout=None, stdout_path=None, stderr_path=None):
        captured["argv"] = list(argv)
        captured["stdin"] = input_bytes
        remote_result = {
            "status": "recorded",
            "version": VERSION,
            "zip_sha256": entry["sha256"],
            "source_commit": COMMIT,
            "report_sha256": hashlib.sha256(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            "public_root_sha256": "a" * 64,
            "platform_qualification": {"linux": "PASS", "windows": "PASS"},
            "windows_qualification": {"public_root_sha256": "a" * 64, "zip_sha256": entry["sha256"], "source_commit": COMMIT},
            "evidence_path": "/remote/evidence.json",
        }
        return {"returncode": 0, "stdout": json.dumps(remote_result).encode(), "stderr": b""}

    monkeypatch.setattr(owner, "_sync_release_mirror", fake_sync)
    monkeypatch.setattr(owner, "_root_info", lambda paths: root_info)
    monkeypatch.setattr(owner, "_ssh_argv", lambda remote_args: ["ssh", "vps", *remote_args])
    monkeypatch.setattr(owner, "_exec", fake_exec)
    result = owner.import_windows_evidence("demo", VERSION, report_path, state_root=state, work_root=work)
    assert result["status"] == "recorded"
    assert Path(result["receipt"]).is_file()
    assert captured["argv"][-8:] == [
        "--output-root",
        "/srv/dangtai/iiot-platform/releases",
        "--version",
        VERSION,
        "--zip-sha256",
        entry["sha256"],
        "--source-commit",
        COMMIT,
    ]
    envelope = json.loads(captured["stdin"].decode("utf-8"))
    assert envelope["kind"] == "factorix-windows-acceptance-evidence"
    assert envelope["public_root"]["sha256"] == "a" * 64
    assert envelope["report"]["status"] == "PASS"

    # Wrong report does not send anything to the VPS.
    bad_report = json.loads(json.dumps(report))
    bad_report["platform_qualification"]["linux"] = "PASS"
    report_path.write_text(json.dumps(bad_report), encoding="utf-8")
    captured.clear()
    with pytest.raises(owner.OwnerError):
        owner.import_windows_evidence("demo", VERSION, report_path, state_root=state, work_root=work)
    assert "stdin" not in captured


# --------------------------------------------------------------------------- publish orchestration
def _fake_release(tmp_path: Path, zip_members: bool = True):
    name = f"FactoriX-{VERSION}-linux-amd64-online.zip"
    zip_path = tmp_path / name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"FactoriX-{VERSION}/images/factorix-images.tar.gz", gzip.compress(b"synthetic tar"))
        if zip_members:
            archive.writestr(f"FactoriX-{VERSION}/RELEASE-NOTES.md", "synthetic notes\n")
            archive.writestr(f"FactoriX-{VERSION}/licenses/THIRD-PARTY-NOTICES.txt", "synthetic notices\n")
    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    release = type(
        "Release",
        (),
        {
            "version": VERSION,
            "platform": "linux/amd64",
            "source_commit": COMMIT,
            "zip_path": zip_path,
            "artifact_name": name,
            "sha256": sha,
            "length": zip_path.stat().st_size,
            "oci_reference": f"factorix/appliance:{VERSION}",
            "oci_manifest_digest": "sha256:" + "b" * 64,
            "oci_config_identity": "sha256:" + "c" * 64,
            "minimum_agent": "1.0.0",
            "minimum_config_schema": 1,
            "manifest_sha256": "d" * 64,
            "package_fingerprint": "e" * 64,
            "compose_sha256": "f" * 64,
        },
    )()
    return release


def _publish_setup(monkeypatch, tmp_path, profile, *, windows_pass=False, wrong_receipt=False, cancel=False):
    from tools.release import channel_publish

    state = make_private_dir(tmp_path / "state")
    keys = make_private_dir(tmp_path / "keys")
    work = tmp_path / "work"
    release = _fake_release(tmp_path)
    from types import SimpleNamespace
    verified = SimpleNamespace(
        zip_length=release.length, zip_sha256=release.sha256, manifest_sha256="d" * 64,
        manifest={"version": VERSION, "source_commit": COMMIT, "alembic_head": manifest.alembic_head(ROOT),
                  "capabilities": {"ota": True}},
    )
    monkeypatch.setattr(owner, "_verify_qualified_zip_for_owner", lambda path: verified)
    root_sha = "a" * 64
    root_info = {
        "bytes": b"root-bytes",
        "sha256": root_sha,
        "root_keyids": ["kid-root"],
        "role_keyids": {"root": ["kid-root"], **{role: [f"kid-{role}"] for role in owner.PUBLISH_ROLES}},
        "version": 1,
        "expires": "2027-12-16T00:00:00Z",
    }
    qualification = {"linux": "PASS", "windows": "PASS" if windows_pass else "NOT_RUN"}
    entry = {
        "state": "qualified",
        "source_commit": COMMIT,
        "sha256": release.sha256,
        "platform_qualification": qualification,
        "windows_qualification": (
            {
                "zip_sha256": release.sha256,
                "source_commit": COMMIT,
                "public_root_sha256": root_sha if not wrong_receipt else "9" * 64,
                "public_root_profile": profile,
                "public_root_channel": owner.PROFILES[profile],
            }
            if windows_pass
            else None
        ),
    }
    calls = []

    monkeypatch.setattr(owner, "_key_dir_entries", lambda key_dir: {role: True for role in owner.ROLES})
    monkeypatch.setattr(owner, "_root_info", lambda paths: dict(root_info))
    monkeypatch.setattr(owner, "_load_signer_key_id", lambda key_dir, role: f"kid-{role}")
    monkeypatch.setattr(owner, "_ensure_public_root_copy", lambda paths, data: Path(tmp_path / "public-root.json"))
    monkeypatch.setattr(owner, "_sync_release_mirror", lambda remote_root, version, paths: {"entry": entry, "source_commit": COMMIT, "sha256": release.sha256, "zip_path": release.zip_path})
    monkeypatch.setattr(channel_publish, "load_qualified_release", lambda output_root, version, platform="linux/amd64", staging_upgrade_only=False: release)
    preflight = {
        "status": "ok",
        "ok": True,
        "blockers": [],
        "warnings": [],
        "checks": {"branch": {"exists": True}, "pages": {"configured": True, "build_type": "workflow", "html_url": dist.PAGES_URL}},
    }
    preflight["checks"].update(authenticated_login=dist.OWNER, staging_package={"exists": True, "visibility": "private"})
    monkeypatch.setattr(dist, "preflight_distribution", lambda: preflight)
    monkeypatch.setattr(dist, "require_internal_publish_ready", lambda pf: None)
    monkeypatch.setattr(dist, "push_image_archive", lambda *args, **kwargs: (calls.append(("push_image", args, kwargs)) or {"manifest_digest": "sha256:" + "1" * 64, "reference": dist.PACKAGE_BY_CHANNEL[owner.PROFILES[profile]] + "@sha256:" + "1" * 64, "config_digest": release.oci_config_identity}))
    monkeypatch.setattr(dist, "verify_anonymous_ghcr_access", lambda *args, **kwargs: calls.append(("anonymous", args, kwargs)) or {"anonymous_manifest_access": kwargs.get("expect_public"), "private": not kwargs.get("expect_public")})
    monkeypatch.setattr(dist, "ensure_public_package", lambda: calls.append(("public_package", (), {})) or {"visibility": "public", "changed": True})
    monkeypatch.setattr(dist, "ensure_github_release", lambda *args, **kwargs: calls.append(("github_release", args, kwargs)) or {"status": "created", "url": "https://github.com/x/y/releases/tag/v" + VERSION})
    monkeypatch.setattr(dist, "publish_pages_directory", lambda *args, **kwargs: calls.append(("pages", args, kwargs)) or {"status": "published"})

    def fake_cli(args, *, timeout=3600):
        args = list(args)
        calls.append(("cli", tuple(args), {}))
        if "publish" in args:
            return {"status": "published", "channel": owner.PROFILES[profile], "version": VERSION}
        if "export-pages" in args:
            output = Path(args[args.index("--output") + 1])
            output.mkdir(parents=True)
            channel = owner.PROFILES[profile]
            base = output / "ota" / channel / "metadata"
            base.mkdir(parents=True)
            (base / "root.json").write_text('{"signed":{"version":1}}', encoding="utf-8")
            (base / "timestamp.json").write_text('{"signed":{"version":1}}', encoding="utf-8")
            return {"status": "exported", "channel": channel, "artifact_copied": False, "output": str(output), "files": []}
        raise AssertionError(args)

    monkeypatch.setattr(owner, "_run_local_cli", fake_cli)
    if cancel:
        monkeypatch.setattr(owner, "_prompt_confirmation", lambda phrase, binding: (_ for _ in ()).throw(owner.OwnerError("cancelled")))
    else:
        monkeypatch.setattr(owner, "_prompt_confirmation", lambda phrase, binding: calls.append(("confirm", phrase, binding)))
    return state, keys, work, release, calls, qualification


def test_publish_staging_is_private_and_uses_upgrade_only_without_publication(monkeypatch, tmp_path):
    state, keys, work, release, calls, _ = _publish_setup(monkeypatch, tmp_path, "staging", windows_pass=False)
    result = owner.publish_release("staging", VERSION, key_dir=keys, state_root=state, work_root=work)
    assert result["status"] == "published"
    assert result["owner_confirmation_required"] is False and result["approval_phrase"] is None
    assert result["github_release"] is None
    assert result["pages"]["published"] is False
    kinds = [item[0] for item in calls]
    assert "confirm" not in kinds and "public_package" not in kinds and "github_release" not in kinds and "pages" not in kinds
    assert kinds.index("push_image") < kinds.index("cli")
    cli_args = [item[1] for item in calls if item[0] == "cli" and "publish" in item[1]][0]
    assert "--staging-upgrade-only" in cli_args
    assert "--oci-manifest-digest" in cli_args
    anonymous = [item for item in calls if item[0] == "anonymous"][0]
    assert anonymous[2]["expect_public"] is False


def test_publish_internal_requires_exact_confirmation_and_orders_publication(monkeypatch, tmp_path):
    state, keys, work, release, calls, _ = _publish_setup(monkeypatch, tmp_path, "demo", windows_pass=True)
    result = owner.publish_release("demo", VERSION, key_dir=keys, state_root=state, work_root=work)
    assert result["status"] == "published"
    assert result["owner_confirmation_required"] is True
    confirmation = [item for item in calls if item[0] == "confirm"][0]
    phrase, binding = confirmation[1], confirmation[2]
    assert phrase == owner._approval_phrase("internal", VERSION, binding)
    assert binding["visibility"] == "public" and binding["package"] == dist.PACKAGE_INTERNAL
    kinds = [item[0] for item in calls]
    assert kinds.index("confirm") < kinds.index("push_image") < kinds.index("cli") < kinds.index("github_release") < kinds.index("pages")
    assert "public_package" in kinds
    assets = next(call[2]["asset_paths"] for call in calls if call[0] == "github_release")
    assert {p.name for p in assets} == {
        f"FactoriX-IIoT-Platform-{VERSION}-{suffix}" for suffix in (
            "windows-x64.zip", "windows-x64.zip.sha256", "linux-x64.zip", "linux-x64.zip.sha256", "install.md"
        )
    }
    assert "Software Updates" in next(p for p in assets if p.suffix == ".md").read_text(encoding="utf-8")
    anonymous = [item for item in calls if item[0] == "anonymous"][0]
    assert anonymous[2]["expect_public"] is True
    cli_args = [item[1] for item in calls if item[0] == "cli" and "publish" in item[1]][0]
    assert "--staging-upgrade-only" not in cli_args
    assert "--channel" in cli_args and cli_args[cli_args.index("--channel") + 1] == "internal"
    assert "root.pem" not in " ".join(cli_args)

    # Cancelled confirmation performs no push/publication/CLI calls at all.
    state2, keys2, work2, _release2, calls2, _ = _publish_setup(monkeypatch, tmp_path / "cancel", "demo", windows_pass=True, cancel=True)
    with pytest.raises(owner.OwnerError):
        owner.publish_release("demo", VERSION, key_dir=keys2, state_root=state2, work_root=work2)
    assert calls2 == []

    # Receipt bound to another public root blocks publish before confirmation.
    state3, keys3, work3, _release3, calls3, _ = _publish_setup(monkeypatch, tmp_path / "wrong", "demo", windows_pass=True, wrong_receipt=True)
    with pytest.raises(owner.OwnerError):
        owner.publish_release("demo", VERSION, key_dir=keys3, state_root=state3, work_root=work3)
    assert calls3 == []


# --------------------------------------------------------------------------- refresh / view
def test_refresh_role_selection_and_cli_arguments(monkeypatch, tmp_path):
    state = make_private_dir(tmp_path / "state")
    keys = make_private_dir(tmp_path / "keys")
    work = tmp_path / "work"
    root_info = {"bytes": b"root", "sha256": "a" * 64, "root_keyids": ["kid"], "role_keyids": {role: ["kid"] for role in owner.ROLES}}
    before_state = {
        "root_doc": {"signed": {"version": 1}},
        "timestamp_doc": {"signed": {"version": 1}},
        "snapshot_doc": {"signed": {"version": 1}},
        "targets_doc": {"signed": {"version": 1, "targets": {"ota/internal/current.json": {}}}},
        "versions": {"root": 1, "targets": 1, "snapshot": 1, "timestamp": 1},
        "expiries": {"root": "2027-01-01T00:00:00Z", "targets": "2027-01-01T00:00:00Z", "snapshot": "2027-01-01T00:00:00Z", "timestamp": "2027-01-01T00:00:00Z"},
    }
    after_state = json.loads(json.dumps(before_state))
    after_state["versions"]["timestamp"] = 2
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)

    # Role cascade when each role is near expiry.
    for expiries, expected in [
        ({"root": "2027-12-01T00:00:00Z", "targets": "2026-12-20T00:00:00Z", "snapshot": "2027-12-01T00:00:00Z", "timestamp": "2027-12-01T00:00:00Z"}, ["targets", "snapshot", "timestamp"]),
        ({"root": "2027-12-01T00:00:00Z", "targets": "2027-12-01T00:00:00Z", "snapshot": "2026-12-20T00:00:00Z", "timestamp": "2027-12-01T00:00:00Z"}, ["snapshot", "timestamp"]),
        ({"root": "2027-12-01T00:00:00Z", "targets": "2027-12-01T00:00:00Z", "snapshot": "2027-12-01T00:00:00Z", "timestamp": "2026-12-20T00:00:00Z"}, ["timestamp"]),
        ({"root": "2027-12-01T00:00:00Z", "targets": "2027-12-01T00:00:00Z", "snapshot": "2027-12-01T00:00:00Z", "timestamp": "2027-12-01T00:00:00Z"}, []),
    ]:
        fake_state = json.loads(json.dumps(before_state))
        fake_state["expiries"] = expiries
        monkeypatch.setattr(owner, "_metadata_state", lambda paths, fs=fake_state: fs)
        roles, _state, warnings = owner._refresh_roles(owner.resolve_paths("demo", key_dir=keys, state_root=state, work_root=work), within_days=7, now=now)
        assert roles == expected
        assert warnings == []

    near_root = json.loads(json.dumps(before_state))
    near_root["expiries"]["root"] = "2026-12-20T00:00:00Z"
    near_root["expiries"]["timestamp"] = "2026-12-20T00:00:00Z"
    monkeypatch.setattr(owner, "_metadata_state", lambda paths: near_root)
    roles, _state, warnings = owner._refresh_roles(owner.resolve_paths("demo", key_dir=keys, state_root=state, work_root=work), within_days=7, now=now)
    assert roles == ["timestamp"] and warnings

    # Orchestration: demo refresh passes only publish keys/roles/TTL, never root key; publishes Pages.
    calls = []
    monkeypatch.setattr(owner, "_key_dir_entries", lambda key_dir: {role: True for role in owner.ROLES})
    monkeypatch.setattr(owner, "_root_info", lambda paths: root_info)
    monkeypatch.setattr(owner, "_ensure_public_root_copy", lambda paths, data: Path(tmp_path / "public-root.json"))
    monkeypatch.setattr(owner, "_refresh_roles", lambda paths, within_days, now: (["timestamp"], before_state, []))
    preflight = {"status": "ok", "ok": True, "blockers": [], "warnings": [], "checks": {"branch": {"exists": True}, "pages": {"configured": True, "build_type": "workflow", "html_url": dist.PAGES_URL}}}
    monkeypatch.setattr(dist, "preflight_distribution", lambda: preflight)
    monkeypatch.setattr(dist, "require_internal_publish_ready", lambda pf: None)
    monkeypatch.setattr(dist, "publish_pages_directory", lambda *args, **kwargs: calls.append(("pages", args, kwargs)) or {"status": "published"})
    states = [after_state]
    monkeypatch.setattr(owner, "_metadata_state", lambda paths: states.pop(0))

    def fake_cli(args, *, timeout=3600):
        args = list(args)
        calls.append(("cli", tuple(args), {}))
        if "refresh" in args:
            return {"status": "refreshed", "action": "refresh", "channel": "internal", "versions": after_state["versions"]}
        if "export-pages" in args:
            output = Path(args[args.index("--output") + 1])
            base = output / "ota" / "internal" / "metadata"
            base.mkdir(parents=True)
            (base / "root.json").write_text("{}", encoding="utf-8")
            (base / "timestamp.json").write_text("{}", encoding="utf-8")
            return {"status": "exported", "channel": "internal", "artifact_copied": False, "output": str(output), "files": []}
        raise AssertionError(args)

    monkeypatch.setattr(owner, "_run_local_cli", fake_cli)
    result = owner.refresh_metadata("demo", within_days=7, now=now, key_dir=keys, state_root=state, work_root=work)
    assert result["status"] == "refreshed" and result["refreshed_roles"] == ["timestamp"]
    assert result["root_modified"] is False and result["pages"]["status"] == "published"
    refresh_args = [item[1] for item in calls if item[0] == "cli" and "refresh" in item[1]][0]
    assert "--role" in refresh_args and refresh_args[refresh_args.index("--role") + 1] == "timestamp"
    assert "--apply" in refresh_args
    assert "--timestamp-ttl-seconds" in refresh_args and refresh_args[refresh_args.index("--timestamp-ttl-seconds") + 1] == str(owner.DEMO_TTL_SECONDS["timestamp"])
    assert "--root-key" not in refresh_args and "--root-ttl-seconds" not in refresh_args
    assert "--now" in refresh_args


def test_view_and_noop_refresh_are_read_only(monkeypatch, tmp_path):
    state = make_private_dir(tmp_path / "state")
    work = tmp_path / "work"
    monkeypatch.setattr(owner, "_profile_status", lambda profile, **kwargs: {"profile": profile, "channel": owner.PROFILES[profile], "initialized": False})
    monkeypatch.setattr(owner, "_remote_release_index", lambda root: {"schema_version": 1, "releases": {}})
    viewed = owner.view_release_output(state_root=state, work_root=work)
    assert viewed["distribution"]["distribution_repository"] == dist.DISTRIBUTION_REPOSITORY
    assert set(viewed["profiles"]) == {"demo", "staging"}

    keys = make_private_dir(tmp_path / "keys")
    root_info = {"bytes": b"root", "sha256": "a" * 64, "root_keyids": ["kid"], "role_keyids": {role: ["kid"] for role in owner.ROLES}}
    state_dict = {"root_doc": {"signed": {}}, "timestamp_doc": {"signed": {}}, "snapshot_doc": {"signed": {}}, "targets_doc": {"signed": {}}, "versions": {"root": 1, "targets": 1, "snapshot": 1, "timestamp": 1}, "expiries": {"root": "2027-01-01T00:00:00Z", "targets": "2027-01-01T00:00:00Z", "snapshot": "2027-01-01T00:00:00Z", "timestamp": "2027-01-01T00:00:00Z"}}
    monkeypatch.setattr(owner, "_key_dir_entries", lambda key_dir: {role: True for role in owner.ROLES})
    monkeypatch.setattr(owner, "_root_info", lambda paths: root_info)
    monkeypatch.setattr(owner, "_ensure_public_root_copy", lambda paths, data: Path(tmp_path / "public.json"))
    monkeypatch.setattr(owner, "_refresh_roles", lambda paths, within_days, now: ([], state_dict, []))
    calls = []
    monkeypatch.setattr(owner, "_run_local_cli", lambda args, **kwargs: calls.append(args))
    monkeypatch.setattr(dist, "preflight_distribution", lambda: {"ok": True, "checks": {"branch": {"exists": True}, "pages": {"configured": True, "source_branch": dist.DISTRIBUTION_BRANCH, "source_path": "/"}}})
    monkeypatch.setattr(dist, "require_internal_publish_ready", lambda pf: None)
    result = owner.refresh_metadata("demo", key_dir=keys, state_root=state, work_root=work)
    assert result["status"] == "unchanged" and result["refreshed_roles"] == []
    assert calls == []


# --------------------------------------------------------------------------- launcher files
def test_launcher_and_tasks_preserve_existing_entries_and_reject_arbitrary_commands():
    raw_tasks = (ROOT / ".vscode" / "tasks.json").read_text(encoding="utf-8")
    assert "executionpolicy" not in raw_tasks.lower() and "bypass" not in raw_tasks.lower()
    tasks_doc = json.loads(raw_tasks)
    labels = {task["label"] for task in tasks_doc["tasks"]}
    assert {
        "FactoriX: Build Installer",
        "FactoriX: Verify Installer",
        "FactoriX: View Release Output",
        "FactoriX: Clean Build Resources",
        "FactoriX: Initialize Release Signing (OTA deferred; Windows local)",
        "FactoriX: Publish Release (OTA deferred; Windows local)",
        "FactoriX: Refresh OTA Metadata (OTA deferred; Windows local)",
    }.issubset(labels)
    by_label = {task["label"]: task for task in tasks_doc["tasks"]}
    assert all(task["type"] == "process" for task in tasks_doc["tasks"])
    assert by_label["FactoriX: Clean Build Resources"]["command"] == "python3"
    assert "cleanup" in by_label["FactoriX: Clean Build Resources"]["args"]
    assert "--dry-run" in by_label["FactoriX: Clean Build Resources"]["args"]
    for label, expected in {
        "FactoriX: Build Installer": ["build", "--version", "${input:factoriXVersion}", "--ref", "${input:factoriXRef}"],
        "FactoriX: Verify Installer": ["verify", "--package", "${input:factoriXZip}"],
        "FactoriX: View Release Output": ["view"],
        "FactoriX: Initialize Release Signing (OTA deferred; Windows local)": ["init", "--profile", "${input:factoriXProfile}"],
        "FactoriX: Publish Release (OTA deferred; Windows local)": ["publish", "--profile", "${input:factoriXProfile}", "--version", "${input:factoriXVersion}", "--approval", "${input:factoriXApproval}"],
        "FactoriX: Refresh OTA Metadata (OTA deferred; Windows local)": ["refresh", "--profile", "${input:factoriXProfile}"],
    }.items():
        task = by_label[label]
        windows = task["windows"]
        assert windows["command"] == "${env:LOCALAPPDATA}/FactoriXRelease/python/Scripts/python.exe"
        assert windows["args"] == ["-B", "-E", "-s", "-m", "tools.release.owner", *expected]
        assert windows["options"]["env"]["PATH"].endswith(";${env:PATH}")
        assert task["command"] == "python3"
        if label.endswith("(OTA deferred; Windows local)"):
            assert "Windows-only task" in task["args"][-1]
    script = (ROOT / "tools" / "release" / "release-owner.ps1").read_text(encoding="utf-8")
    lowered = script.lower()
    assert "executionpolicy" not in lowered and "bypass" not in lowered
    for forbidden in ("invoke-expression", "iex ", "start-process", "wsl.exe", "cmd.exe", "ssh.exe"):
        assert forbidden not in lowered
    assert "FACTORIX_RELEASE_PYTHON" in script
    assert "SSH_CONNECTION" in script
    assert "ValidateSet('init', 'build', 'publish', 'refresh', 'view', 'verify', 'accept-windows', 'import-windows-evidence')" in script


@pytest.mark.parametrize("platform, variable", [("win32", "SSH_CONNECTION"), ("win32", "SSH_CLIENT"), ("linux", "WSL_INTEROP")])
def test_owner_cli_refuses_nonlocal_publish_before_registry_login(monkeypatch, capsys, platform, variable):
    monkeypatch.setattr(owner.sys, "platform", platform)
    monkeypatch.setenv(variable, "synthetic")
    monkeypatch.setattr(owner.dist, "temporary_registry_login", lambda: pytest.fail("registry login is a side effect"))
    assert owner.main(["publish", "--profile", "staging", "--version", VERSION]) == 1
    assert "Windows SSH or WSL" in capsys.readouterr().err


def test_preflight_uses_current_user_and_rejects_arbitrary_endpoints():
    assert dist._gh_path("user") == "user"
    for endpoint in ("users", "repos/../user", "https://invalid.example", "graphql", "user/keys"):
        with pytest.raises(dist.DistributionError):
            dist._gh_path(endpoint)


@pytest.mark.parametrize("package", [None, {"name": "unrelated", "visibility": "public"},
                                    {"name": dist.PUBLIC_PACKAGE_NAME, "visibility": "private"}])
def test_package_visibility_requires_explicit_owner_action(monkeypatch, package):
    monkeypatch.setattr(dist, "_gh_api_json", lambda *args, **kwargs: package)
    monkeypatch.setattr(dist, "_gh_api_text", lambda *a, **kw: pytest.fail("unexpected mutation"))
    with pytest.raises(dist.DistributionBlocked):
        dist.ensure_public_package()


def test_published_installers_require_exact_assets_notes_and_commit(tmp_path, monkeypatch):
    zip_file = tmp_path / "FactoriX.zip"
    zip_file.write_bytes(b"approved")
    digest = hashlib.sha256(zip_file.read_bytes()).hexdigest()
    notes = tmp_path / "notes.md"
    notes.write_text("Demo", encoding="utf-8")
    release = {
        "prerelease": False, "draft": False, "tag_name": "v1.0.0", "body": "Demo",
        "html_url": f"https://github.com/{dist.DISTRIBUTION_REPOSITORY}/releases/tag/v1.0.0",
        "assets": [{"name": zip_file.name, "digest": "sha256:" + digest}],
    }
    ref = {"sha": COMMIT}
    monkeypatch.setattr(dist, "_gh_api_json", lambda url, **kw: ref if "/commits/" in url else release)
    monkeypatch.setattr(dist, "_http_download_sha256", lambda url: (200, 8, digest))
    monkeypatch.setattr(dist, "_run", lambda *args, **kw: pytest.fail("unexpected release mutation"))

    def verify():
        return dist.ensure_github_release(
            "1.0.0", source_commit=COMMIT, notes_path=notes, asset_paths=[zip_file], notes_text="Demo",
        )

    assert verify()["prerelease"] is False
    ref["sha"] = "1" * 40
    with pytest.raises(dist.DistributionBlocked, match="tag"):
        verify()
    ref["sha"] = COMMIT
    release["assets"] = []
    with pytest.raises(dist.DistributionBlocked, match="asset"):
        verify()
