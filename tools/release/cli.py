"""FactoriX developer entry point for offline release builds."""
from argparse import ArgumentParser
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import builder, channel as channel_metadata, channel_publish, images, manifest, packaging, source
from .channel_store import LocalFileTransport
from .cleanup import cleanup
from .inventory import locked, promote, read_index, version_key, write_index

REPO = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = REPO.parent / "releases"


def utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_layout(root: Path) -> None:
    for name in ("staging", "candidates", "qualified", "reports", "cache"):
        path = root / name
        if path.is_symlink():
            raise ValueError(f"Release {name} may not be a symlink")
        path.mkdir(mode=0o700, exist_ok=True)


def build(args, root: Path) -> dict:
    from .validation import accept
    from .report import write_reports

    version = version_key(args.version)
    if root == REPO or REPO in root.parents:
        raise ValueError("Release media and state must be outside the Git worktree")
    with locked(root):
        ensure_layout(root)
        builder.require_capacity(root)
        builder.assert_local_engine()
        index = read_index(root)
        if version in index["releases"] or (root / "qualified" / version).exists() or (root / "candidates" / version).exists():
            raise FileExistsError(f"Release version {version} already exists; choose a new version")
        app_alias = f"factorix/appliance:{version}"
        if images.image_id(app_alias) is not None:
            raise FileExistsError(f"Docker alias {app_alias} already exists; refusing to overwrite it")
        started = utc()
        with tempfile.TemporaryDirectory(prefix=f"build-{version}-", dir=root / "staging") as tmp:
            work = Path(tmp); src = work / "source"
            commit = source.committed_source(REPO, args.ref, src)
            builder.ensure_builder()
            builder.build_launchers(src, work / "bin")
            builder.require_capacity(root)
            builder.build_app(src, app_alias, version, commit, started)
            created_aliases = {"app": {"alias": app_alias, "image_id": images.image_id(app_alias), "temporary_alias": True}}
            try:
                item = images.inspect(app_alias)
                if item["Config"]["Labels"].get("org.opencontainers.image.revision") != commit:
                    raise ValueError("App image does not have the requested Git revision")
                created_aliases.update(images.locked_images(src / "infrastructure/distribution/image-lock.json"))
                media = work / "images.tar.gz"
                sizes = images.export_images(created_aliases, media)
            finally:
                images.remove_export_aliases(created_aliases)
            instances = created_aliases
            meta = manifest.make_manifest(src, version, commit, sizes.pop("identities"))
            bundle = work / f"FactoriX-{version}"
            info = {"created_at": started, "channel": "internal-demo", "source_commit": commit, "platform": args.platform,
                    "packaging": "offline", "images": instances, "image_archive": sizes}
            packaging.assemble(src, work / "bin", bundle, meta, info, media)
            candidate = root / "candidates" / version
            candidate.mkdir(mode=0o700)
            zip_name = f"FactoriX-{version}-linux-amd64-offline.zip"
            zip_path = candidate / zip_name
            packaging.make_zip(bundle, zip_path)
            if packaging.verify(zip_path) != meta:
                raise ValueError("Verified ZIP manifest differs from the created manifest")
            sha = zip_path.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
            entry = {"state": "candidate", "source_commit": commit, "sha256": sha, "pinned": False, "started_at": started}
            index["releases"][version] = entry
            write_index(root, index)
            if args.skip_acceptance:
                return {"state": "candidate", "zip": str(zip_path), "sha256": sha, "qualification": "NOT_RUN"}
            try:
                with tempfile.TemporaryDirectory(prefix="acceptance ", dir=work) as test_work:
                    report = accept(zip_path, Path(test_work), meta)
                report.update({"source_commit": commit, "version": version, "sha256": sha,
                               "zip_name": zip_name, "zip_bytes": zip_path.stat().st_size, "started_at": started})
                write_reports(candidate, report)
                if str(report.get("status", "")).upper() != "PASS":
                    raise RuntimeError("Linux acceptance did not pass; see candidate report")
                if packaging.digest(zip_path) != sha:
                    raise RuntimeError("ZIP bytes changed during qualification")
                promoted = promote(root, candidate, version)
                entry.update(state="qualified", qualified_at=utc(), platform_qualification={"linux": "PASS", "windows": "NOT_RUN"})
                write_index(root, index)
                return {"state": "qualified", "zip": str(promoted / zip_name), "sha256": sha,
                        "qualification": entry["platform_qualification"]}
            except Exception:
                entry["state"] = "failed"
                write_index(root, index)
                raise


def parser() -> ArgumentParser:
    p = ArgumentParser(prog="python3 -m tools.release")
    p.add_argument("--output-root", type=Path, default=DEFAULT_ROOT)
    subs = p.add_subparsers(dest="command", required=True)
    b = subs.add_parser("build")
    b.add_argument("--ref", default="HEAD")
    b.add_argument("--version", required=True)
    b.add_argument("--platform", choices=["linux/amd64"], default="linux/amd64")
    b.add_argument("--package", choices=["offline"], default="offline")
    b.add_argument("--output-root", type=Path, default=DEFAULT_ROOT)
    b.add_argument("--skip-acceptance", action="store_true")
    v = subs.add_parser("verify")
    v.add_argument("--package", type=Path, required=True)
    subs.add_parser("list")
    for action in ("pin", "unpin"):
        pin = subs.add_parser(action)
        pin.add_argument("--version", required=True)
    c = subs.add_parser("cleanup")
    c.add_argument("--dry-run", action="store_true")
    c.add_argument("--yes", action="store_true")

    ch = subs.add_parser("channel")
    ch_sub = ch.add_subparsers(dest="channel_command", required=True)
    cv = ch_sub.add_parser("verify")
    cv.add_argument("--metadata", type=Path, required=True)
    cv.add_argument("--release-metadata", type=Path, default=None)
    cv.add_argument("--keyring", type=Path, required=True)
    cv.add_argument("--previous", type=Path, default=None)
    cv.add_argument("--kind", choices=channel_metadata.KINDS, default=None)
    cv.add_argument("--channel", choices=channel_metadata.CHANNELS, default=None)
    cv.add_argument("--version", default=None)
    cv.add_argument("--platform", choices=channel_metadata.PLATFORMS, default=None)
    cv.add_argument("--sha256", dest="sha256", default=None)
    cv.add_argument("--oci-digest", default=None)
    cv.add_argument("--now", default=None)
    ci = ch_sub.add_parser("inspect")
    ci.add_argument("--metadata", type=Path, required=True)
    ci.add_argument("--release-metadata", type=Path, default=None)
    ci.add_argument("--keyring", type=Path, required=True)
    ci.add_argument("--kind", choices=channel_metadata.KINDS, default=None)
    ci.add_argument("--now", default=None)

    for name in ("publish", "withdraw"):
        action = subs.add_parser(name)
        action.add_argument("--version", required=True)
        action.add_argument("--channel", choices=channel_metadata.CHANNELS, default=channel_publish.DEFAULT_CHANNEL)
        if name == "publish":
            action.add_argument("--platform", choices=channel_metadata.PLATFORMS, default=channel_publish.DEFAULT_PLATFORM)
        action.add_argument("--repository", type=Path, default=None)
        action.add_argument("--keyring", type=Path, required=True)
        action.add_argument("--signing-key", type=Path, default=None)
        action.add_argument("--key-id", default=None)
        action.add_argument("--allow-stable", action="store_true")
        action.add_argument("--apply", action="store_true")
        action.add_argument("--dry-run", action="store_true")
        action.add_argument("--now", default=None)
        action.add_argument("--revoke-key-id", action="append", default=[])

    pr = subs.add_parser("promote")
    pr.add_argument("--version", required=True)
    pr.add_argument("--from-channel", choices=channel_metadata.CHANNELS, default=channel_publish.DEFAULT_CHANNEL)
    pr.add_argument("--to-channel", choices=channel_metadata.CHANNELS, required=True)
    pr.add_argument("--platform", choices=channel_metadata.PLATFORMS, default=channel_publish.DEFAULT_PLATFORM)
    pr.add_argument("--repository", type=Path, default=None)
    pr.add_argument("--keyring", type=Path, required=True)
    pr.add_argument("--signing-key", type=Path, default=None)
    pr.add_argument("--key-id", default=None)
    pr.add_argument("--allow-stable", action="store_true")
    pr.add_argument("--apply", action="store_true")
    pr.add_argument("--dry-run", action="store_true")
    pr.add_argument("--now", default=None)
    pr.add_argument("--revoke-key-id", action="append", default=[])
    return p


def _parse_now(value: str | None):
    return None if value is None else channel_metadata.parse_utc_timestamp(value, "now")


def _channel_command(args) -> dict:
    keyring = channel_metadata.load_keyring(args.keyring)
    now = _parse_now(args.now)
    raw = channel_metadata.read_metadata_file(args.metadata)
    if args.channel_command == "verify":
        if args.release_metadata is not None:
            release_raw = channel_metadata.read_metadata_file(args.release_metadata)
            previous = channel_metadata.read_metadata_file(args.previous) if args.previous is not None else None
            channel_doc, release_doc = channel_metadata.verify_release_pair(
                raw,
                release_raw,
                keyring=keyring,
                now=now,
                expected_channel=args.channel,
                expected_version=args.version,
                expected_platform=args.platform,
                expected_artifact_sha256=args.sha256,
                expected_oci_digest=args.oci_digest,
                previous_channel=previous,
            )
            return {
                "verified": True,
                "kind": "channel",
                "channel": channel_doc.payload["channel"],
                "sequence": channel_doc.payload["sequence"],
                "action": channel_doc.payload["action"],
                "version": channel_doc.payload["version"] or channel_doc.payload["withdrawn_version"],
                "key_id": channel_doc.key_id,
                "metadata_sha256": channel_doc.sha256,
                "release_metadata_sha256": release_doc.sha256 if release_doc is not None else None,
                "expires_at": channel_doc.payload["expires_at"],
            }
        previous = channel_metadata.read_metadata_file(args.previous) if args.previous is not None else None
        document = channel_metadata.verify_signed_document(
            raw,
            keyring=keyring,
            now=now,
            expected_kind=args.kind,
            expected_channel=args.channel,
            expected_platform=args.platform,
            expected_version=args.version,
            expected_artifact_sha256=args.sha256,
            expected_oci_digest=args.oci_digest,
            previous=previous,
        )
        return {
            "verified": True,
            "kind": document.payload["kind"],
            "channel": document.payload["channel"],
            "sequence": document.payload["sequence"],
            "action": document.payload.get("action"),
            "version": document.payload.get("version") or document.payload.get("withdrawn_version"),
            "key_id": document.key_id,
            "metadata_sha256": document.sha256,
            "expires_at": document.payload["expires_at"],
        }
    if args.release_metadata is not None:
        release_raw = channel_metadata.read_metadata_file(args.release_metadata)
        channel_doc, release_doc = channel_metadata.verify_release_pair(raw, release_raw, keyring=keyring, now=now)
        return {
            "verified": True,
            "channel": channel_doc.payload,
            "release": release_doc.payload if release_doc is not None else None,
            "signature": {
                "channel_key_id": channel_doc.key_id,
                "release_key_id": release_doc.key_id if release_doc is not None else None,
            },
            "sha256": {"channel": channel_doc.sha256, "release": release_doc.sha256 if release_doc is not None else None},
        }
    document = channel_metadata.verify_signed_document(raw, keyring=keyring, now=now, expected_kind=args.kind)
    return {"verified": True, "key_id": document.key_id, "status": document.status, "sha256": document.sha256, "payload": document.payload}


def _publication_command(args, root: Path) -> dict:
    if args.apply and args.dry_run:
        raise ValueError("--apply and --dry-run are mutually exclusive")
    apply = bool(args.apply)
    repository = args.repository if args.repository is not None else root / channel_publish.DEFAULT_REPOSITORY_NAME
    repository = Path(repository).resolve()
    if repository == REPO or REPO in repository.parents:
        raise ValueError("Channel repository state must be outside the Git worktree")
    keyring = channel_metadata.load_keyring(args.keyring)
    signing_key = None
    if apply:
        if args.signing_key is None or not args.key_id:
            raise ValueError("--signing-key and --key-id are required with --apply")
        signing_key = channel_metadata.load_private_key_file(args.signing_key)
    now = _parse_now(args.now)
    transport = LocalFileTransport(repository)
    if args.command == "publish":
        return channel_publish.publish_release(
            root,
            args.version,
            transport=transport,
            keyring=keyring,
            signing_key=signing_key,
            key_id=args.key_id,
            channel=args.channel,
            platform=args.platform,
            apply=apply,
            allow_stable=args.allow_stable,
            now=now,
            revoked_key_ids=tuple(args.revoke_key_id),
        )
    if args.command == "promote":
        return channel_publish.promote_release(
            root,
            args.version,
            transport=transport,
            keyring=keyring,
            signing_key=signing_key,
            key_id=args.key_id,
            from_channel=args.from_channel,
            to_channel=args.to_channel,
            platform=args.platform,
            apply=apply,
            allow_stable=args.allow_stable,
            now=now,
            revoked_key_ids=tuple(args.revoke_key_id),
        )
    return channel_publish.withdraw_release(
        root,
        args.version,
        transport=transport,
        keyring=keyring,
        signing_key=signing_key,
        key_id=args.key_id,
        channel=args.channel,
        apply=apply,
        allow_stable=args.allow_stable,
        now=now,
        revoked_key_ids=tuple(args.revoke_key_id),
    )


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    root = args.output_root.resolve()
    try:
        if args.command == "channel":
            value = _channel_command(args)
        elif args.command in {"publish", "promote", "withdraw"}:
            value = _publication_command(args, root)
        elif args.command == "build":
            value = build(args, root)
        elif args.command == "verify":
            value = packaging.verify(args.package)
        elif args.command == "list":
            value = read_index(root)
        elif args.command == "cleanup" and not args.yes:
            value = cleanup(root, True)
        elif args.command == "cleanup" and args.dry_run:
            value = cleanup(root, True)
        else:
            with locked(root):
                if args.command == "cleanup":
                    value = cleanup(root, False)
                else:
                    value = read_index(root)
                    row = value["releases"][version_key(args.version)]
                    if row["state"] != "qualified":
                        raise ValueError("Only a qualified release can be pinned")
                    row["pinned"] = args.command == "pin"
                    write_index(root, value)
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, RuntimeError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"FactoriX release: {exc}", file=sys.stderr)
        return 1
