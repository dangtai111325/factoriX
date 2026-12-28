"""S01 dry-run and bounded copy for a single signal on an isolated TDengine clone."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from uuid import UUID

from factorix.platform.operational_v2 import OfflineOperationalV2, PilotError
from factorix.platform.tdengine import OP_STABLES, TDEngineClient, TDEngineConfig, TDEngineError


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True, type=UUID)
    parser.add_argument("--signal", required=True, type=UUID)
    parser.add_argument("--type", dest="value_type", required=True, choices=sorted(OP_STABLES))
    parser.add_argument("--db-prefix", default="fx_t_")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="Read only. Exit 3 if the copy is incomplete.")
    mode.add_argument("--copy", metavar="SOURCE_SHA256", help="Copy missing rows after validating the dry-run digest.")
    parser.add_argument("--confirm-offline-tenant", type=UUID, help="Confirm all writers are stopped on the clone.")
    args = parser.parse_args(argv)
    if args.copy is not None:
        if not re.fullmatch("[0-9a-f]{64}", args.copy) or args.confirm_offline_tenant != args.tenant:
            parser.error("Copy needs the source digest and confirmation of the same offline tenant UUID.")
    elif args.confirm_offline_tenant is not None:
        parser.error("Offline confirmation is for --copy only.")
    return args


async def run(args: argparse.Namespace) -> int:
    dsn = os.environ.get("FACTORIX_OFFLINE_TDENGINE_DSN")
    if not dsn:
        raise PilotError("OFFLINE_DSN_REQUIRED")
    async with TDEngineClient(TDEngineConfig(dsn, db_prefix=args.db_prefix, max_workers=1)) as client:
        pilot = OfflineOperationalV2(client, args.tenant)
        result = await pilot.compare(args.signal, args.value_type, apply_checksum=args.copy)
    print(json.dumps({
        "action": "copy" if args.copy else "verify" if args.verify else "inventory",
        "tenant": str(args.tenant), "signal": str(args.signal), "value_type": args.value_type, **result,
    }, sort_keys=True))
    return 3 if args.verify and not result["equal"] else 0


def main(argv: list[str]) -> int:
    args = arguments(argv)
    try:
        if args.copy is None:
            return asyncio.run(run(args))
        # A local interlock complements the operator's offline confirmation.
        # It cannot exclude another checkout or independent writer.
        try:
            import fcntl
        except ImportError:
            raise PilotError("POSIX_COPY_REQUIRED") from None
        with open(__file__, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise PilotError("COPY_LOCK_UNAVAILABLE") from None
            return asyncio.run(run(args))
    except PilotError as exc:
        reason = str(exc)
    except (TDEngineError, TimeoutError, ValueError, KeyError, TypeError):
        reason = "DATABASE_OR_SOURCE_ERROR"
    except Exception:
        # Never leak driver details, connection strings or source payloads in diagnostics.
        reason = "PILOT_FAILED"
    print(json.dumps({"error": reason}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
