"""FactoriX developer entry point for offline release builds."""
from argparse import ArgumentParser
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import builder, images, manifest, packaging, source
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
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    root = args.output_root.resolve()
    try:
        if args.command == "build":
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
