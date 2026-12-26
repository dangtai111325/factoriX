"""FactoriX developer entry point for release builds."""
from argparse import ArgumentParser
from datetime import datetime, timedelta, timezone
import json
import os
import secrets
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import builder, channel as channel_metadata, channel_client, channel_export, channel_keys, channel_publish, images, manifest, packaging, source
from . import ota_profile, windows_key_acl
from .cleanup import cleanup
from .inventory import locked, promote, promote_rebuild, read_index, rebuild_original, version_key, write_index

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
    profile = args.package
    rebuild_from = getattr(args, "rebuild_from_sha256", None)
    staging_root = getattr(args, "staging_root", None)
    if staging_root is not None and (profile != "online" or rebuild_from is not None):
        raise ValueError("Only a new online prerelease can use a staging root")
    if rebuild_from is not None and (profile != "online" or args.skip_acceptance):
        raise ValueError("A rebuild requires online packaging and Linux acceptance")
    if profile not in {"online", "offline"}:
        raise ValueError("Unsupported package profile")
    if root == REPO or REPO in root.parents:
        raise ValueError("Release media and state must be outside the Git worktree")
    with locked(root):
        ensure_layout(root)
        builder.require_capacity(root)
        builder.assert_local_engine()
        index = read_index(root)
        build_id = None
        if rebuild_from is not None:
            rebuild_original(root, index, version, rebuild_from)
            other = root / "candidates" / version
            if other.exists() or other.is_symlink():
                raise FileExistsError(f"Candidate for {version} already exists")
            build_id = secrets.token_hex(16)
        elif version in index["releases"] or (root / "qualified" / version).exists() or (root / "candidates" / version).exists():
            raise FileExistsError(f"Release version {version} already exists; choose a new version")
        build_key = f"{version}-r{build_id}" if build_id else version
        started = utc()
        with tempfile.TemporaryDirectory(prefix=f"build-{version}-", dir=root / "staging") as tmp:
            work = Path(tmp); src = work / "source"
            commit = source.committed_source(REPO, args.ref, src)
            ota_channel = None
            if profile == "online" and rebuild_from is None:
                ota_channel = ota_profile.prepare_archive(src, version, staging_root=staging_root)
            elif rebuild_from is not None:
                # Legacy installer-only rebuilds must never inherit a new embedded trust root.
                (src / "apps/bootstrap/src/ota-trust-root.json").write_bytes(b"null\n")
            # An earlier installer-only build may already own the plain version tag.
            # Never reuse or replace it, even on a clean install of the OTA baseline.
            tag = f"{version}-ota-{commit[:12]}" if ota_channel else build_key
            app_alias = f"factorix/appliance:{tag}"
            if images.image_id(app_alias) is not None:
                raise FileExistsError(f"Docker alias {app_alias} already exists; refusing to overwrite it")
            builder.ensure_builder()
            builder.build_launchers(src, work / "bin")
            builder.require_capacity(root)
            builder.build_app(src, app_alias, version, commit, started)
            created_aliases = {"app": {"alias": app_alias, "image_id": images.image_id(app_alias), "temporary_alias": True}}
            try:
                dependency_pins = images.online_dependency_images(src / "infrastructure/distribution/image-lock.json") if profile == "online" else {}
                item = images.inspect(app_alias)
                if item["Config"]["Labels"].get("org.opencontainers.image.revision") != commit:
                    raise ValueError("App image does not have the requested Git revision")
                if profile == "offline":
                    created_aliases.update(images.locked_images(src / "infrastructure/distribution/image-lock.json"))
                media = work / "images.tar.gz"
                sizes = images.export_images(created_aliases, media)
            finally:
                images.remove_export_aliases(created_aliases)
            instances = created_aliases
            exported_identities = sizes.pop("identities")
            if profile == "online":
                exported_identities.update(dependency_pins)
            meta = manifest.make_manifest(src, version, commit, exported_identities, packaging=profile)
            if build_id and meta.get("capabilities", {}).get("ota") is not False:
                raise ValueError("Rebuilds cannot enable OTA")
            bundle = work / f"FactoriX-{version}"
            info = {"created_at": started, "channel": "internal-demo", "source_commit": commit, "platform": args.platform,
                    "packaging": profile, "version": version, "alembic_head": meta["alembic_head"],
                    "images": instances, "image_archive": sizes}
            if profile == "online":
                info["dependency_pins"] = dependency_pins
                if ota_channel:
                    info["ota_channel"] = ota_channel
                    info["ota_root_sha256"] = ota_profile.ROOT_SHA256[ota_channel]
            if build_id:
                info.update(build_id=build_id, supersedes_sha256=rebuild_from)
            packaging.assemble(src, work / "bin", bundle, meta, info, media)
            candidate = root / "candidates" / build_key
            candidate.mkdir(mode=0o700)
            zip_name = f"FactoriX-{version}-linux-amd64-{profile}.zip"
            zip_path = candidate / zip_name
            packaging.make_zip(bundle, zip_path)
            if packaging.verify(zip_path) != meta:
                raise ValueError("Verified ZIP manifest differs from the created manifest")
            sha = zip_path.with_suffix(".zip.sha256").read_text(encoding="ascii").split()[0]
            entry = {"state": "candidate", "source_commit": commit, "sha256": sha, "pinned": False, "started_at": started}
            if build_id:
                entry.update(build_id=build_id, supersedes_sha256=rebuild_from)
            else:
                index["releases"][version] = entry
                write_index(root, index)
            if args.skip_acceptance:
                return {"state": "candidate", "zip": str(zip_path), "sha256": sha, "qualification": "NOT_RUN"}
            try:
                with tempfile.TemporaryDirectory(prefix="acceptance ", dir=work) as test_work:
                    report = accept(zip_path, Path(test_work), meta)
                report.update({"source_commit": commit, "version": version, "sha256": sha,
                               "zip_name": zip_name, "zip_bytes": zip_path.stat().st_size, "started_at": started})
                if build_id:
                    report["build_id"] = build_id
                write_reports(candidate, report)
                if str(report.get("status", "")).upper() != "PASS":
                    raise RuntimeError("Linux acceptance did not pass; see candidate report")
                if packaging.digest(zip_path) != sha:
                    raise RuntimeError("ZIP bytes changed during qualification")
                entry.update(state="qualified", qualified_at=utc(), platform_qualification={"linux": "PASS", "windows": "NOT_RUN"})
                if build_id:
                    promoted = promote_rebuild(root, candidate, version, index, entry)
                else:
                    promoted = promote(root, candidate, version)
                    write_index(root, index)
                return {"state": "qualified", "zip": str(promoted / zip_name), "sha256": sha,
                        "qualification": entry["platform_qualification"], **({"build_id": build_id} if build_id else {})}
            except Exception:
                if not build_id:
                    entry["state"] = "failed"
                    write_index(root, index)
                raise


def _add_ttl_arguments(target, roles=("targets", "snapshot", "timestamp")):
    for role in roles:
        target.add_argument(f"--{role}-ttl-seconds", dest=f"{role}_ttl_seconds", type=int, default=None)


def _ttl_overrides(args):
    ttls = {}
    for role in ("root", "targets", "snapshot", "timestamp"):
        value = getattr(args, f"{role}_ttl_seconds", None)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 10 * 365 * 24 * 60 * 60:
            raise ValueError(f"--{role}-ttl-seconds must be a positive bounded integer")
        ttls[role] = timedelta(seconds=value)
    return ttls or None


def parser() -> ArgumentParser:
    p = ArgumentParser(prog="python3 -m tools.release")
    p.add_argument("--output-root", type=Path, default=DEFAULT_ROOT)
    subs = p.add_subparsers(dest="command", required=True)
    b = subs.add_parser("build")
    b.add_argument("--ref", default="HEAD")
    b.add_argument("--version", required=True)
    b.add_argument("--platform", choices=["linux/amd64"], default="linux/amd64")
    b.add_argument("--package", choices=["online", "offline"], default="online")
    b.add_argument("--output-root", type=Path, default=DEFAULT_ROOT)
    b.add_argument("--skip-acceptance", action="store_true")
    b.add_argument("--staging-root", type=Path, help="Pinned staging public root for a private online prerelease")
    b.add_argument("--rebuild-from-sha256", help="Rebuild an online installer-only version from its current qualified ZIP SHA-256")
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

    kg = ch_sub.add_parser("keygen")
    kg.add_argument("--role", choices=channel_metadata.ROLES, required=True)
    kg.add_argument(
        "--key-dir",
        type=Path,
        required=True,
        help="Existing owner-only directory outside the Git worktree (0700 on POSIX; protected NTFS directory ACL on Windows)",
    )
    kg.add_argument("--apply", action="store_true")

    ci = ch_sub.add_parser("init")
    ci.add_argument("--repository", type=Path, required=True)
    ci.add_argument("--channel", choices=channel_metadata.ALL_CHANNELS, default=channel_metadata.DEFAULT_CHANNEL)
    for role in channel_metadata.ROLES:
        ci.add_argument(f"--{role}-key", action="append", required=True)
        ci.add_argument(f"--{role}-threshold", type=int, default=1)
    ci.add_argument("--apply", action="store_true")
    ci.add_argument("--dry-run", action="store_true")
    ci.add_argument("--now", default=None)
    _add_ttl_arguments(ci, ("root", "targets", "snapshot", "timestamp"))

    cv = ch_sub.add_parser("verify")
    cv.add_argument("--repository", type=Path, required=True)
    cv.add_argument("--root", type=Path, required=True)
    cv.add_argument("--channel", choices=channel_metadata.ALL_CHANNELS, default=channel_metadata.DEFAULT_CHANNEL)
    cv.add_argument("--version", default=None)
    cv.add_argument("--platform", choices=channel_metadata.PLATFORMS, default=None)
    cv.add_argument("--sha256", dest="sha256", default=None)
    cv.add_argument("--oci-digest", default=None)
    cv.add_argument("--no-artifact", action="store_true")

    cx = ch_sub.add_parser("inspect")
    cx.add_argument("--repository", type=Path, required=True)
    cx.add_argument("--root", type=Path, required=True)
    cx.add_argument("--channel", choices=channel_metadata.ALL_CHANNELS, default=channel_metadata.DEFAULT_CHANNEL)
    cx.add_argument("--version", default=None)
    cx.add_argument("--platform", choices=channel_metadata.PLATFORMS, default=None)

    ce = ch_sub.add_parser("export-pages")
    ce.add_argument("--repository", type=Path, required=True)
    ce.add_argument("--root", type=Path, required=True)
    ce.add_argument("--channel", choices=channel_metadata.ALL_CHANNELS, default=channel_metadata.DEFAULT_CHANNEL)
    ce.add_argument("--output", type=Path, required=True)

    rf = ch_sub.add_parser("refresh")
    rf.add_argument("--repository", type=Path, required=True)
    rf.add_argument("--channel", choices=channel_metadata.ALL_CHANNELS, default=channel_metadata.DEFAULT_CHANNEL)
    rf.add_argument("--targets-key", action="append", default=[])
    rf.add_argument("--snapshot-key", action="append", default=[])
    rf.add_argument("--timestamp-key", action="append", default=[])
    rf.add_argument("--role", action="append", choices=channel_publish.REFRESH_ROLES, default=[])
    rf.add_argument("--apply", action="store_true")
    rf.add_argument("--dry-run", action="store_true")
    rf.add_argument("--now", default=None)
    _add_ttl_arguments(rf, ("targets", "snapshot", "timestamp"))

    cr = ch_sub.add_parser("rotate-root")
    cr.add_argument("--repository", type=Path, required=True)
    cr.add_argument("--channel", choices=channel_metadata.ALL_CHANNELS, default=channel_metadata.DEFAULT_CHANNEL)
    cr.add_argument("--old-root-key", action="append", required=True)
    cr.add_argument("--new-root-key", action="append", required=True)
    cr.add_argument("--new-root-threshold", type=int, default=1)
    cr.add_argument("--apply", action="store_true")
    cr.add_argument("--dry-run", action="store_true")
    cr.add_argument("--now", default=None)
    _add_ttl_arguments(cr, ("root",))

    for name in ("publish", "withdraw"):
        action = subs.add_parser(name)
        action.add_argument("--version", required=True)
        action.add_argument("--channel", choices=channel_metadata.ALL_CHANNELS, default=channel_publish.DEFAULT_CHANNEL)
        if name == "publish":
            action.add_argument("--platform", choices=channel_metadata.PLATFORMS, default=channel_publish.DEFAULT_PLATFORM)
            action.add_argument("--oci-manifest-digest", default=None)
            action.add_argument(
                "--staging-upgrade-only",
                action="store_true",
                help="Explicit private staging-only schema-2 publish for a qualified Linux artifact without Windows PASS; never modifies qualification receipts",
            )
        action.add_argument("--repository", type=Path, default=None)
        action.add_argument("--targets-key", action="append", default=[])
        action.add_argument("--snapshot-key", action="append", default=[])
        action.add_argument("--timestamp-key", action="append", default=[])
        action.add_argument("--apply", action="store_true")
        action.add_argument("--dry-run", action="store_true")
        action.add_argument("--now", default=None)
        _add_ttl_arguments(action, ("targets", "snapshot", "timestamp"))

    pr = subs.add_parser("promote")
    pr.add_argument("--version", required=True)
    pr.add_argument("--from-channel", choices=channel_metadata.ALL_CHANNELS, default=channel_publish.DEFAULT_CHANNEL)
    pr.add_argument("--to-channel", choices=channel_metadata.ALL_CHANNELS, required=True)
    pr.add_argument("--platform", choices=channel_metadata.PLATFORMS, default=channel_publish.DEFAULT_PLATFORM)
    pr.add_argument("--repository", type=Path, default=None)
    pr.add_argument("--targets-key", action="append", default=[])
    pr.add_argument("--snapshot-key", action="append", default=[])
    pr.add_argument("--timestamp-key", action="append", default=[])
    pr.add_argument("--apply", action="store_true")
    pr.add_argument("--dry-run", action="store_true")
    pr.add_argument("--now", default=None)
    _add_ttl_arguments(pr, ("targets", "snapshot", "timestamp"))
    return p


def _parse_now(value: str | None):
    return None if value is None else channel_metadata.parse_utc_timestamp(value, "now")


def _ensure_outside_repo(repository: Path) -> Path:
    resolved = Path(repository).resolve()
    if resolved == REPO or REPO in resolved.parents:
        raise ValueError("Channel repository state must be outside the Git worktree")
    return resolved


def _channel_command(args) -> dict:
    now = _parse_now(getattr(args, "now", None))
    if args.channel_command == "verify":
        repository = _ensure_outside_repo(args.repository)
        return channel_client.verify_channel(
            repository,
            args.channel,
            args.root,
            expected_version=args.version,
            expected_platform=args.platform,
            expected_artifact_sha256=args.sha256,
            expected_oci_digest=args.oci_digest,
            verify_artifact=not args.no_artifact,
        )
    if args.channel_command == "inspect":
        repository = _ensure_outside_repo(args.repository)
        return channel_client.inspect_channel(
            repository,
            args.channel,
            args.root,
            expected_version=args.version,
            expected_platform=args.platform,
        )
    if args.channel_command == "export-pages":
        # Check resolved boundaries here, but let the exporter inspect the original paths for symlinks.
        _ensure_outside_repo(args.repository)
        _ensure_outside_repo(args.output)
        return channel_export.export_pages(args.repository, args.channel, args.root, args.output)
    if args.channel_command == "refresh":
        if args.apply and args.dry_run:
            raise ValueError("--apply and --dry-run are mutually exclusive")
        repository = _ensure_outside_repo(args.repository)
        apply = bool(args.apply)
        has_keys = bool(args.targets_key or args.snapshot_key or args.timestamp_key)
        signers = None
        if apply or has_keys:
            signers = channel_metadata.load_role_signers(
                {
                    "targets": args.targets_key,
                    "snapshot": args.snapshot_key,
                    "timestamp": args.timestamp_key,
                }
            )
        roles = list(args.role or [])
        if not roles:
            if args.targets_key:
                roles.append("targets")
            if args.snapshot_key:
                roles.append("snapshot")
            if args.timestamp_key:
                roles.append("timestamp")
        if not roles:
            roles = ["timestamp"]
        return channel_publish.refresh_channel_metadata(
            repository,
            args.channel,
            signers=signers,
            apply=apply,
            now=now,
            roles=roles,
            ttls=_ttl_overrides(args),
        )
    if args.channel_command == "keygen":
        if not args.apply:
            raise ValueError("Key generation requires --apply; no key was written")
        resolved = Path(args.key_dir).resolve()
        if resolved == REPO or REPO in resolved.parents or resolved in REPO.parents:
            raise ValueError("Key directory must be separate from the Git worktree")
        return channel_keys.generate_role_key(args.role, args.key_dir)
    if args.apply and args.dry_run:
        raise ValueError("--apply and --dry-run are mutually exclusive")
    apply = bool(args.apply)
    if args.channel_command == "init":
        if os.name == "nt" and sys.platform == "win32":
            try:
                windows_key_acl._conventional_windows_path(args.repository)
            except windows_key_acl.WindowsKeyPolicyError as exc:
                raise ValueError(str(exc)) from None
            resolved = Path(args.repository).resolve()
            if resolved == REPO or REPO in resolved.parents or resolved in REPO.parents:
                raise ValueError("Channel repository state must be outside the Git worktree")
            repository = Path(args.repository)
        else:
            repository = _ensure_outside_repo(args.repository)
        paths = {
            "root": args.root_key,
            "targets": args.targets_key,
            "snapshot": args.snapshot_key,
            "timestamp": args.timestamp_key,
        }
        signers = channel_metadata.load_role_signers(paths)
        thresholds = {
            "root": args.root_threshold,
            "targets": args.targets_threshold,
            "snapshot": args.snapshot_threshold,
            "timestamp": args.timestamp_threshold,
        }
        return channel_metadata.initialize_repository(
            repository,
            args.channel,
            role_signers=signers,
            thresholds=thresholds,
            apply=apply,
            now=now,
            ttls=_ttl_overrides(args),
        )
    if args.channel_command == "rotate-root":
        repository = _ensure_outside_repo(args.repository)
        old_signers = [channel_metadata.load_signer(Path(path)) for path in args.old_root_key]
        new_signers = [channel_metadata.load_signer(Path(path)) for path in args.new_root_key]
        return channel_metadata.rotate_root(
            repository,
            args.channel,
            old_root_signers=old_signers,
            new_root_signers=new_signers,
            new_threshold=args.new_root_threshold,
            apply=apply,
            now=now,
            ttls=_ttl_overrides(args),
        )
    raise ValueError(f"Unknown channel command: {args.channel_command}")


def _publication_command(args, root: Path) -> dict:
    if args.apply and args.dry_run:
        raise ValueError("--apply and --dry-run are mutually exclusive")
    apply = bool(args.apply)
    repository = args.repository if args.repository is not None else root / channel_publish.DEFAULT_REPOSITORY_NAME
    repository = _ensure_outside_repo(repository)
    now = _parse_now(args.now)
    ttls = _ttl_overrides(args)
    signers = None
    if apply:
        signers = channel_metadata.load_role_signers(
            {
                "targets": args.targets_key,
                "snapshot": args.snapshot_key,
                "timestamp": args.timestamp_key,
            }
        )
        channel_metadata._require_role_signers(signers, ("targets", "snapshot", "timestamp"))
    if args.command == "publish":
        return channel_publish.publish_release(
            root,
            args.version,
            repository=repository,
            channel=args.channel,
            platform=args.platform,
            signers=signers,
            apply=apply,
            now=now,
            oci_manifest_digest=args.oci_manifest_digest,
            ttls=ttls,
            staging_upgrade_only=bool(getattr(args, "staging_upgrade_only", False)),
        )
    if args.command == "promote":
        return channel_publish.promote_release(
            root,
            args.version,
            repository=repository,
            from_channel=args.from_channel,
            to_channel=args.to_channel,
            platform=args.platform,
            signers=signers,
            apply=apply,
            now=now,
            ttls=ttls,
        )
    return channel_publish.withdraw_release(
        root,
        args.version,
        repository=repository,
        channel=args.channel,
        signers=signers,
        apply=apply,
        now=now,
        ttls=ttls,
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
