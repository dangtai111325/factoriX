"""Command-line entrypoint for the G3 recovery slice (``python -m tools.recovery``)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .adapters import (
    ConfigIdentityAdapter,
    PostgresAdapter,
    RabbitMqAdapter,
    SpoolAdapter,
    TdengineAdapter,
    TdengineLogicalDumpAdapter,
    extract_tdengine_logical_staging,
)
from .archive import (
    DEFAULT_CHUNK_SIZE,
    ArchiveWriter,
    extract_verified,
    utc_now_iso,
    verify_archive,
)
from .barrier import MaintenanceBarrier
from .docker_ops import PgEndpoint, pg_target_identity
from .errors import GuardError, RecoveryError
from .fsutil import read_secure_bytes
from .keys import generate_key_file, load_key_source
from .manifest import ARCHIVE_VERSION, require_complete_archive
from .postgres import restore_postgres


def _add_key_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--key-file", help="owner-only (0600) file containing a 32-byte key (hex or raw)")
    group.add_argument("--passphrase-file", help="owner-only (0600) passphrase file (scrypt KDF)")


def _add_pg_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pg-container", help="synthetic container name (fxrec-test-...)")
    parser.add_argument("--pg-database", help="PostgreSQL database name")
    parser.add_argument("--pg-user", help="PostgreSQL user name")
    parser.add_argument("--pg-password-file", help="owner-only (0600) file containing the PostgreSQL password")
    parser.add_argument("--run-id", default=None, help="optional expected factorix.recovery.run label")


def _load_pg_endpoint(args: argparse.Namespace) -> PgEndpoint | None:
    pairs = [args.pg_container, args.pg_database, args.pg_user, args.pg_password_file]
    if not any(pairs):
        return None
    if not all(pairs):
        raise GuardError("--pg-container, --pg-database, --pg-user and --pg-password-file must be supplied together")
    raw = read_secure_bytes(args.pg_password_file, max_bytes=1024, require_private=True, label="PostgreSQL password file")
    try:
        secret = raw.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        raise GuardError("PostgreSQL password file is not valid UTF-8") from None
    if not secret or "\x00" in secret or "\n" in secret or "\r" in secret:
        raise GuardError("PostgreSQL password file is empty or malformed")
    return PgEndpoint(
        container=args.pg_container,
        database=args.pg_database,
        user=args.pg_user,
        password=secret,
    )


def _parse_release(args: argparse.Namespace) -> dict[str, Any] | None:
    release: dict[str, Any] = {}
    if args.release_version:
        release["version"] = args.release_version
    if args.source_commit:
        release["commit"] = args.source_commit
    if args.image_id:
        images: dict[str, str] = {}
        for item in args.image_id:
            if "=" not in item:
                raise GuardError("--image-id must be formatted as name=image_id")
            name, _, value = item.partition("=")
            if not name or not value or len(name) > 64 or len(value) > 256:
                raise GuardError("--image-id value is malformed")
            images[name] = value
        release["image_ids"] = images
    return release or None


def _not_applicable(key: str, reason: str) -> dict[str, Any]:
    mapping = {
        "postgres": "no PostgreSQL endpoint supplied; PostgreSQL component not backed up",
        "spool": "no spool SQLite file supplied; spool component not backed up",
        "config_identity": "no config/identity state directory supplied; component not backed up",
    }
    return {"status": "NOT_APPLICABLE", "reason": mapping.get(key, reason), "files": []}


def _manifest_summary(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": manifest["schema"],
        "backup_id": manifest["backup_id"],
        "created_at": manifest["created_at"],
        "completeness": manifest["completeness"],
        "scope": manifest["scope"],
        "production_restore_eligible": manifest["completeness"] == "complete",
        "files": len(manifest["files"]),
        "components": {
            key: {"status": entry["status"], "reason": entry.get("reason"), "files": len(entry.get("files", []))}
            for key, entry in manifest["components"].items()
        },
        "restore_compatibility": manifest["restore"]["compatibility"],
        "truthful_limitations": manifest["truthful_limitations"],
    }


def _cmd_gen_key(args: argparse.Namespace) -> dict[str, Any]:
    generate_key_file(args.key_file)
    return {"status": "ok", "key_file": str(args.key_file), "mode": "0600", "key_bytes": 32}


def _cmd_target_id(args: argparse.Namespace) -> dict[str, Any]:
    endpoint = _load_pg_endpoint(args)
    if endpoint is None:
        raise GuardError("target-id requires PostgreSQL endpoint arguments")
    return pg_target_identity(endpoint, run_id=args.run_id)


def _cmd_backup(args: argparse.Namespace) -> dict[str, Any]:
    key_source = load_key_source(key_file=args.key_file, passphrase_file=args.passphrase_file)
    endpoint = _load_pg_endpoint(args)
    release = _parse_release(args)
    if bool(args.tdengine_dump_dir) != bool(args.tdengine_database):
        raise GuardError("--tdengine-dump-dir and --tdengine-database must be supplied together")
    if not args.drill_subset:
        raise GuardError(
            "full complete backup is unavailable in this G3 slice because TDengine and RabbitMQ adapters "
            "are staged NOT_APPLICABLE; partial drill archives require explicit --drill-subset"
        )
    if endpoint is not None and not args.barrier_dir:
        raise GuardError("PostgreSQL backup requires --barrier-dir for coordinated maintenance barrier state")
    if endpoint is not None and not args.required_participant:
        raise GuardError(
            "coordinated PostgreSQL backup requires at least one --required-participant pause/acknowledgement "
            "and renewal before snapshot"
        )
    started_at = utc_now_iso()
    barrier: MaintenanceBarrier | None = None
    lease = None
    pause_ids: dict[str, str] | None = None
    barrier_info: dict[str, Any] = {
        "protocol": "factorix.recovery.barrier/1",
        "used": False,
        "epoch": None,
        "token_sha256": None,
    }
    try:
        with ArchiveWriter(
            args.archive,
            key_source=key_source,
            backup_id=args.backup_id,
            chunk_size=args.chunk_size,
        ) as writer:
            if args.barrier_dir:
                barrier = MaintenanceBarrier(args.barrier_dir)
                lease = barrier.acquire(
                    holder=args.barrier_holder,
                    ttl_seconds=args.barrier_ttl,
                    reason=f"coordinated recovery backup {writer.backup_id}",
                    required_participants=tuple(args.required_participant or ()),
                    block_reads=not args.no_block_reads,
                )
                barrier_info = {
                    "protocol": lease.protocol,
                    "used": True,
                    "epoch": lease.epoch,
                    "token_sha256": lease.token_sha256(),
                    "holder": lease.holder,
                    "acquired_at": lease.acquired_at,
                    "block_reads": lease.block_reads,
                    "required_participants": list(lease.required_participants),
                }
                if lease.required_participants:
                    barrier.wait_for_participants(lease, timeout=args.barrier_wait_timeout)
                # Renew coordinator lease and reject stale/expired/fenced lease or stale participant acks
                # immediately before the snapshot starts.
                lease = barrier.heartbeat(lease)
                validation = barrier.assert_snapshot_ready(
                    lease, require_participants=bool(lease.required_participants)
                )
                pause_ids = validation["pause_ids"]
                barrier_info.update(
                    {
                        "validated_before_snapshot": True,
                        "snapshot_ready_validated_at": validation["validated_at"],
                        "acknowledged_participants": validation["acknowledged"],
                    }
                )
            components: dict[str, Any] = {}
            targets: dict[str, Any] = {}
            postgres_major: int | None = None
            if endpoint is not None:
                pg_adapter = PostgresAdapter(
                    endpoint,
                    max_checksum_rows=args.max_checksum_rows,
                    run_id=args.run_id,
                )
                entry, target = pg_adapter.backup(writer)
                components["postgres"] = entry
                targets["postgres"] = target
                postgres_major = target.get("postgres_major")
            else:
                components["postgres"] = _not_applicable("postgres", "")
            spool_adapter = SpoolAdapter(args.spool_file)
            entry, target = spool_adapter.backup(writer)
            components["spool"] = entry
            if target:
                targets["spool"] = target
            config_adapter = ConfigIdentityAdapter(args.config_dir)
            entry, target = config_adapter.backup(writer)
            components["config_identity"] = entry
            if target:
                targets["config_identity"] = target
            td_adapter = (
                TdengineLogicalDumpAdapter(args.tdengine_dump_dir, args.tdengine_database)
                if args.tdengine_dump_dir
                else TdengineAdapter()
            )
            for staged in (td_adapter, RabbitMqAdapter()):
                entry, target = staged.backup(writer)
                components[staged.key] = entry
                targets[staged.key] = target
            source: dict[str, Any] = {"targets": targets}
            if release is not None:
                source["release"] = release
            if lease is not None:
                lease = barrier.heartbeat(lease)  # type: ignore[union-attr]
                validation = barrier.assert_snapshot_ready(  # type: ignore[union-attr]
                    lease,
                    require_participants=bool(lease.required_participants),
                    expected_pause_ids=pause_ids,
                )
                barrier_info["heartbeat_at"] = utc_now_iso()
                barrier_info["pre_finish_validated_at"] = validation["validated_at"]
            completed_at = utc_now_iso()
            restore_compat = {
                "compatibility": {
                    "min_archive_version": ARCHIVE_VERSION,
                    "postgres_major": postgres_major,
                    "fresh_target_required": True,
                    "clean_supported": False,
                    "target_allow_marker_required": True,
                    "components": {
                        key: ("restore_supported" if entry["status"] == "BACKED_UP" else "not_applicable_staged")
                        for key, entry in components.items()
                    },
                },
                "instructions": (
                    "Restore PostgreSQL only into a fresh synthetic container with a matching allow marker; "
                    "file components restore into a fresh directory without overwrite. No --clean/overwrite path exists. "
                    "Partial drill archives require explicit --allow-partial-drill and are not production/OTA prerequisites."
                ),
            }
            manifest = writer.finish(
                components=components,
                source=source,
                cutoff={
                    "started_at": started_at,
                    "completed_at": completed_at,
                    "barrier": barrier_info,
                },
                restore=restore_compat,
                created_at=started_at,
                allow_partial=bool(args.drill_subset),
            )
            if barrier is not None and lease is not None:
                barrier.release(lease)
                barrier_info["released_at"] = utc_now_iso()
                lease = None
        return {
            "status": "ok",
            "archive": str(args.archive),
            "manifest": _manifest_summary(manifest),
            "barrier": barrier_info,
        }
    except Exception:
        if barrier is not None and lease is not None:
            try:
                barrier.release(lease)
            except Exception:
                pass
        raise


def _cmd_verify(args: argparse.Namespace) -> dict[str, Any]:
    key_source = load_key_source(key_file=args.key_file, passphrase_file=args.passphrase_file)
    verified = verify_archive(args.archive, key_source)
    try:
        if args.require_complete:
            require_complete_archive(
                verified.manifest,
                allow_partial_drill=False,
                purpose="OTA/production prerequisite verification",
            )
        summary = _manifest_summary(verified.manifest)
        return {
            "status": "ok",
            "valid": True,
            "archive": str(args.archive),
            "manifest": summary,
        }
    finally:
        verified.close()


def _cmd_restore(args: argparse.Namespace) -> dict[str, Any]:
    key_source = load_key_source(key_file=args.key_file, passphrase_file=args.passphrase_file)
    endpoint = _load_pg_endpoint(args)
    if endpoint is not None and not args.allow_marker_file:
        raise GuardError("PostgreSQL restore requires --allow-marker-file matching the target fingerprint")
    verified = verify_archive(args.archive, key_source)
    try:
        manifest = verified.manifest
        require_complete_archive(
            manifest,
            allow_partial_drill=bool(args.allow_partial_drill),
            purpose="production full restore/OTA prerequisite",
        )
        if args.tdengine_dump_only:
            if not args.allow_partial_drill:
                raise GuardError("--tdengine-dump-only requires explicit --allow-partial-drill")
            if not args.files_target_dir:
                raise GuardError("--tdengine-dump-only requires --files-target-dir")
            if endpoint is not None:
                raise GuardError("--tdengine-dump-only cannot be combined with PostgreSQL restore")
            if manifest["components"]["rmq"]["status"] == "BACKED_UP":
                raise GuardError("--tdengine-dump-only refuses archives with backed-up RabbitMQ data")
            extracted = extract_tdengine_logical_staging(verified, args.files_target_dir)
            skipped = {
                key: {"status": entry["status"], "reason": entry.get("reason")}
                for key, entry in manifest["components"].items()
                if key != "tdengine" and entry["status"] != "BACKED_UP"
            }
            return {
                "status": "ok",
                "archive": str(args.archive),
                "backup_id": manifest["backup_id"],
                "completeness": manifest["completeness"],
                "drill_partial_override": bool(args.allow_partial_drill and manifest["completeness"] != "complete"),
                "restored": {"tdengine_staging": extracted},
                "not_restored": skipped,
                "staged_files": extracted["staged_files"],
                "engine_restored": False,
            }
        unhandled = [
            key for key in ("tdengine", "rmq") if manifest["components"][key]["status"] == "BACKED_UP"
        ]
        if unhandled:
            raise GuardError(
                f"archive contains backed-up components this restore slice cannot restore: {sorted(unhandled)}"
            )
        restored: dict[str, Any] = {}
        if endpoint is not None:
            restored["postgres"] = restore_postgres(
                verified,
                endpoint,
                args.allow_marker_file,
                max_checksum_rows=args.max_checksum_rows,
                run_id=args.run_id,
                allow_partial_drill=bool(args.allow_partial_drill),
            )
        if args.files_target_dir:
            file_components = {
                key
                for key in ("spool", "config_identity")
                if manifest["components"][key]["status"] == "BACKED_UP"
            }
            if not file_components:
                raise GuardError("archive contains no backed-up file components to restore")
            extract_verified(verified, args.files_target_dir, components=file_components)
            restored["files"] = {"components": sorted(file_components), "target": str(args.files_target_dir)}
        if not restored:
            raise GuardError("nothing requested to restore (provide PostgreSQL endpoint or --files-target-dir)")
        skipped = {
            key: {"status": entry["status"], "reason": entry.get("reason")}
            for key, entry in manifest["components"].items()
            if entry["status"] != "BACKED_UP"
        }
        return {
            "status": "ok",
            "archive": str(args.archive),
            "backup_id": manifest["backup_id"],
            "completeness": manifest["completeness"],
            "drill_partial_override": bool(args.allow_partial_drill and manifest["completeness"] != "complete"),
            "restored": restored,
            "not_restored": skipped,
        }
    finally:
        verified.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.recovery", description="FactoriX G3 recovery slice")
    sub = parser.add_subparsers(dest="command", required=True)

    p_key = sub.add_parser("gen-key", help="generate a CSPRNG 32-byte key file (0600)")
    p_key.add_argument("--key-file", required=True)
    p_key.set_defaults(func=_cmd_gen_key)

    p_target = sub.add_parser("target-id", help="compute the redacted restore target fingerprint")
    _add_pg_args(p_target)
    p_target.set_defaults(func=_cmd_target_id)

    p_backup = sub.add_parser("backup", help="create an encrypted archive and manifest trailer")
    p_backup.add_argument("--archive", required=True)
    _add_key_args(p_backup)
    p_backup.add_argument("--backup-id", default=None)
    p_backup.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    p_backup.add_argument("--max-checksum-rows", type=int, default=50000)
    p_backup.add_argument("--release-version", default=None)
    p_backup.add_argument("--source-commit", default=None)
    p_backup.add_argument("--image-id", action="append", default=[], help="optional component=image_id")
    _add_pg_args(p_backup)
    p_backup.add_argument("--spool-file", default=None)
    p_backup.add_argument("--config-dir", default=None)
    p_backup.add_argument("--barrier-dir", default=None)
    p_backup.add_argument("--barrier-holder", default="cli-backup")
    p_backup.add_argument("--barrier-ttl", type=int, default=300)
    p_backup.add_argument("--barrier-wait-timeout", type=float, default=10.0)
    p_backup.add_argument("--required-participant", action="append", default=[])
    p_backup.add_argument("--no-block-reads", action="store_true")
    p_backup.add_argument("--tdengine-dump-dir", default=None, help="owner-private native taosdump staging directory (partial drill only)")
    p_backup.add_argument("--tdengine-database", default=None, help="safe database name under --tdengine-dump-dir")
    p_backup.add_argument(
        "--drill-subset",
        action="store_true",
        help="explicitly create a partial drill archive (required because TDengine/RabbitMQ adapters are staged)",
    )
    p_backup.set_defaults(func=_cmd_backup)

    p_verify = sub.add_parser("verify", help="verify authentication, manifest and per-file checksums")
    p_verify.add_argument("--archive", required=True)
    _add_key_args(p_verify)
    p_verify.add_argument(
        "--require-complete",
        action="store_true",
        help="reject partial drill archives (required for OTA/production prerequisite verification)",
    )
    p_verify.set_defaults(func=_cmd_verify)

    p_restore = sub.add_parser("restore", help="guarded restore from an encrypted archive")
    p_restore.add_argument("--archive", required=True)
    _add_key_args(p_restore)
    _add_pg_args(p_restore)
    p_restore.add_argument("--allow-marker-file", default=None)
    p_restore.add_argument("--max-checksum-rows", type=int, default=None)
    p_restore.add_argument("--files-target-dir", default=None)
    p_restore.add_argument(
        "--allow-partial-drill",
        action="store_true",
        help="explicit drill override for partial archives; never valid for production full restore/OTA",
    )
    p_restore.add_argument(
        "--tdengine-dump-only",
        action="store_true",
        help="extract only verified TDengine logical staging files into a fresh directory (no engine restore)",
    )
    p_restore.set_defaults(func=_cmd_restore)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except RecoveryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0
