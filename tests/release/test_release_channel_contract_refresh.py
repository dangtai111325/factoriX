"""Focused schema/qualification/refresh tests for Demo V1 channel tooling."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import copy
import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

tuf = pytest.importorskip("tuf.api.metadata")
crypto = pytest.importorskip("securesystemslib.signer")

from tools.release import channel as ch  # noqa: E402
from tools.release import channel_publish, windows_channel_store  # noqa: E402

VERSION = "1.0.0-demo.1"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _private_dir(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt" and sys.platform == "win32":
        windows_channel_store.create_owner_only_directory(path.resolve())
    else:
        path.mkdir(mode=0o700)
    return path


def _make_keys(base: Path) -> dict[str, Path]:
    key_dir = _private_dir(base / "keys")
    result = {}
    for role in ch.ROLES:
        signer = crypto.CryptoSigner.generate_ed25519()
        path = key_dir / f"{role}.pem"
        if os.name == "nt" and sys.platform == "win32":
            windows_channel_store.write_owner_only_bytes(path, signer.private_bytes, replace=False)
        else:
            path.write_bytes(signer.private_bytes)
            path.chmod(0o600)
        result[role] = path
    return result


def _signers(paths: dict[str, Path], roles=ch.ROLES):
    return {role: [ch.load_signer(paths[role])] for role in roles}


def _remote_doc(channel: str = "staging") -> dict:
    return {
        "repository": ch.REMOTE_REPOSITORY_BY_CHANNEL[channel],
        "platform": "linux/amd64",
        "manifest_digest": "sha256:" + "d" * 64,
        "config_identity": "sha256:" + "c" * 64,
        "manifest_length": 2048,
    }


def _base_values() -> dict:
    return dict(
        version=VERSION,
        source_commit=COMMIT,
        platform="linux/amd64",
        artifact_name=f"FactoriX-{VERSION}-linux-amd64-online.zip",
        artifact_length=123,
        artifact_sha256="a" * 64,
        oci_reference=f"factorix/appliance:{VERSION}",
        oci_manifest_digest="sha256:" + "b" * 64,
        oci_config_identity="sha256:" + "c" * 64,
        minimum_agent="1.0.0",
        minimum_config_schema=1,
    )


def _contract() -> dict:
    return {
        "alembic_head": "0012_demo",
        "dependencies": {
            name: {
                "alias": f"factorix-deps/{name}:{VERSION}",
                "image_id": "sha256:" + "1" * 64,
                "manifest_digest": "sha256:" + "2" * 64,
            }
            for name in ch.APP_CONTRACT_DEPENDENCIES
        },
        "release_notes": "notes\n",
    }


def test_app_contract_schema2_is_optional_for_old_readers_and_strict() -> None:
    remote = _remote_doc()
    contract = _contract()
    document = ch.make_release_metadata(**_base_values(), remote_oci=remote, app_contract=contract)
    assert document["schema_version"] == 2
    assert document["app_contract"] == contract
    assert ch.validate_release_metadata(document, expected_channel="staging") is document

    legacy = ch.make_release_metadata(**_base_values(), remote_oci=remote)
    assert legacy["schema_version"] == 2 and "app_contract" not in legacy
    assert ch.validate_release_metadata(legacy, expected_channel="staging") is legacy

    with pytest.raises(ch.MetadataError):
        ch.make_release_metadata(**_base_values(), app_contract=contract)

    def reject(mutator) -> None:
        candidate = copy.deepcopy(document)
        mutator(candidate)
        with pytest.raises(ch.MetadataError):
            ch.validate_release_metadata(candidate, expected_channel="staging")

    reject(lambda d: d["app_contract"].__setitem__("alembic_head", "bad-dash"))
    reject(lambda d: d["app_contract"].__setitem__("alembic_head", ""))
    reject(lambda d: d["app_contract"].__setitem__("release_notes", "é" * 4001))
    reject(lambda d: d["app_contract"].__setitem__("release_notes", 5))
    reject(lambda d: d["app_contract"].__setitem__("extra", 1))
    reject(lambda d: d["app_contract"]["dependencies"].pop("tdengine"))
    reject(lambda d: d["app_contract"]["dependencies"].__setitem__("app", _contract()["dependencies"]["postgres"]))
    for field, bad in (
        ("alias", "Upper/repo:tag"),
        ("alias", "repo@sha256:abc"),
        ("alias", "repo/tag with space"),
        ("alias", "repo//name:tag"),
        ("alias", "repo:-bad"),
        ("image_id", "sha256:" + "A" * 64),
        ("image_id", "sha256:" + "1" * 63),
        ("manifest_digest", "sha256:xyz"),
    ):
        reject(lambda d, f=field, v=bad: d["app_contract"]["dependencies"]["postgres"].__setitem__(f, v))
    max_notes = copy.deepcopy(contract)
    max_notes["release_notes"] = "é" * 4000  # exactly 8000 UTF-8 bytes
    assert ch.validate_app_contract(max_notes)["release_notes"] == max_notes["release_notes"]
    empty_notes = copy.deepcopy(contract)
    empty_notes["release_notes"] = ""
    assert ch.validate_app_contract(empty_notes)["release_notes"] == ""


def test_qualification_gate_staging_upgrade_only_is_explicit_and_never_claims_pass() -> None:
    entry = {"state": "qualified", "platform_qualification": {"linux": "PASS", "windows": "NOT_RUN"}}
    with pytest.raises(ch.QualificationError, match="windows/amd64"):
        channel_publish.require_qualified(entry, VERSION)
    assert channel_publish.require_qualified(entry, VERSION, staging_upgrade_only=True) == {
        "linux/amd64": "PASS",
        "windows/amd64": "NOT_RUN",
    }
    missing = {"state": "qualified", "platform_qualification": {"linux": "PASS"}}
    assert channel_publish.require_qualified(missing, VERSION, staging_upgrade_only=True)["windows/amd64"] == "MISSING"
    passed = {"state": "qualified", "platform_qualification": {"linux": "PASS", "windows": "PASS"}}
    assert channel_publish.require_qualified(passed, VERSION, staging_upgrade_only=True)["windows/amd64"] == "PASS"
    for windows in ("FAIL", "CONFLICT", "MALFORMED"):
        bad = {"state": "qualified", "platform_qualification": {"linux": "PASS", "windows": windows}}
        with pytest.raises(ch.QualificationError):
            channel_publish.require_qualified(bad, VERSION, staging_upgrade_only=True)
    for entry_bad in (
        {"state": "candidate", "platform_qualification": {"linux": "PASS", "windows": "NOT_RUN"}},
        {"state": "qualified", "platform_qualification": {"linux": "NOT_RUN", "windows": "NOT_RUN"}},
    ):
        with pytest.raises(ch.QualificationError):
            channel_publish.require_qualified(entry_bad, VERSION, staging_upgrade_only=True)


def test_init_ttls_and_refresh_roles_bump_only_requested_roles(tmp_path: Path) -> None:
    base = tmp_path.resolve()
    keys = _make_keys(base)
    repo = _private_dir(base / "repo")
    start = _now()
    init_ttls = {
        "root": timedelta(days=10),
        "targets": timedelta(minutes=30),
        "snapshot": timedelta(minutes=20),
        "timestamp": timedelta(minutes=10),
    }
    initialized = ch.initialize_repository(
        repo,
        "staging",
        role_signers=_signers(keys),
        apply=True,
        now=start,
        ttls=init_ttls,
    )
    assert initialized["status"] == "initialized"
    for role in ch.ROLES:
        data = (repo / "staging" / "metadata" / ("timestamp.json" if role == "timestamp" else f"1.{role}.json")).read_bytes()
        md = ch.Metadata.from_bytes(data)
        assert md.signed.version == 1
        assert md.signed.expires == start + init_ttls[role]

    # dry-run timestamp-only leaves metadata untouched
    before = {p.name: p.read_bytes() for p in (repo / "staging" / "metadata").iterdir() if p.is_file()}
    now1 = start + timedelta(minutes=1)
    planned = channel_publish.refresh_channel_metadata(
        repo,
        "staging",
        apply=False,
        now=now1,
        roles=["timestamp"],
        ttls={"timestamp": timedelta(minutes=5)},
    )
    assert planned["status"] == "planned" and planned["dry_run"] is True
    assert planned["roles"] == ["timestamp"]
    assert planned["metadata_versions"] == {"root": 1, "targets": 1, "snapshot": 1, "timestamp": 2}
    assert planned["expiries"]["timestamp"] == ch.format_utc(now1 + timedelta(minutes=5))
    after = {p.name: p.read_bytes() for p in (repo / "staging" / "metadata").iterdir() if p.is_file()}
    assert before == after

    # timestamp-only refresh leaves targets/snapshot untouched
    timestamp_only = {"timestamp": _signers(keys, ("timestamp",))["timestamp"]}
    with pytest.raises(ch.PolicyError):
        channel_publish.refresh_channel_metadata(
            repo,
            "staging",
            signers=timestamp_only,
            apply=True,
            now=now1,
            roles=["timestamp"],
            ttls={"timestamp": timedelta(minutes=5)},
        )
    timestamp_result = channel_publish.refresh_channel_metadata(
        repo,
        "staging",
        signers=_signers(keys),
        apply=True,
        now=now1,
        roles=["timestamp"],
        ttls={"timestamp": timedelta(minutes=5)},
    )
    assert timestamp_result["status"] == "refreshed"
    assert timestamp_result["metadata_versions"] == {"root": 1, "targets": 1, "snapshot": 1, "timestamp": 2}
    timestamp_md = ch.Metadata.from_bytes((repo / "staging" / "metadata" / "timestamp.json").read_bytes())
    assert timestamp_md.signed.version == 2
    assert timestamp_md.signed.expires == now1 + timedelta(minutes=5)
    assert (repo / "staging" / "metadata" / "1.targets.json").read_bytes() == before["1.targets.json"]
    assert (repo / "staging" / "metadata" / "1.snapshot.json").read_bytes() == before["1.snapshot.json"]

    # requesting snapshot requires snapshot+timestamp signers and re-signs both
    now2 = now1 + timedelta(minutes=1)
    with pytest.raises(ch.PolicyError):
        channel_publish.refresh_channel_metadata(
            repo,
            "staging",
            signers=timestamp_only,
            apply=True,
            now=now2,
            roles=["snapshot"],
        )
    snapshot_result = channel_publish.refresh_channel_metadata(
        repo,
        "staging",
        signers=_signers(keys, ("snapshot", "timestamp")),
        apply=True,
        now=now2,
        roles=["snapshot"],
        ttls={"snapshot": timedelta(minutes=6), "timestamp": timedelta(minutes=7)},
    )
    assert snapshot_result["roles"] == ["snapshot", "timestamp"]
    assert snapshot_result["metadata_versions"] == {"root": 1, "targets": 1, "snapshot": 2, "timestamp": 3}
    assert (repo / "staging" / "metadata" / "1.targets.json").read_bytes() == before["1.targets.json"]
    snapshot_md = ch.Metadata.from_bytes((repo / "staging" / "metadata" / "2.snapshot.json").read_bytes())
    timestamp_md = ch.Metadata.from_bytes((repo / "staging" / "metadata" / "timestamp.json").read_bytes())
    assert snapshot_md.signed.expires == now2 + timedelta(minutes=6)
    assert timestamp_md.signed.expires == now2 + timedelta(minutes=7)
    assert timestamp_md.signed.snapshot_meta.version == 2

    # targets refresh pulls snapshot and timestamp and preserves target metadata content
    now3 = now2 + timedelta(minutes=1)
    targets_result = channel_publish.refresh_channel_metadata(
        repo,
        "staging",
        signers=_signers(keys),
        apply=True,
        now=now3,
        roles=["targets"],
        ttls={"targets": timedelta(minutes=8), "snapshot": timedelta(minutes=9), "timestamp": timedelta(minutes=10)},
    )
    assert targets_result["roles"] == ["targets", "snapshot", "timestamp"]
    assert targets_result["metadata_versions"] == {"root": 1, "targets": 2, "snapshot": 3, "timestamp": 4}
    targets_md = ch.Metadata.from_bytes((repo / "staging" / "metadata" / "2.targets.json").read_bytes())
    assert targets_md.signed.targets == {}
    assert targets_md.signed.expires == now3 + timedelta(minutes=8)
    with pytest.raises(ch.PolicyError, match="Unsupported refresh role"):
        channel_publish.refresh_channel_metadata(repo, "staging", apply=False, roles=["root"])
    with pytest.raises(ch.PolicyError, match="Stable"):
        channel_publish.refresh_channel_metadata(repo, "stable", apply=False, roles=["timestamp"])
