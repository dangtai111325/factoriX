"""One report at a time per leader. Short leases fence late renders and cancellations."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from factorix.application.health.system import disk_stats
from factorix.application.integration_outputs.events import enqueue_report
from factorix.modules.common import fetch_one, execute, jsonb
from factorix.platform.db import session_factory
from factorix.platform.errors import AppError
from factorix.platform.settings import get_settings

from .catalog import access
from .contracts import Period
from .engine import MAX_READINGS, MAX_ROWS, common_spans, evaluate_block, summarize_coverage
from .calculations import coverage
from .jobs import authorize_run, run_due
from .render import render

logger = logging.getLogger(__name__)
LEASE = 120
MAX_SECONDS = 90


class LeaseLost(Exception):
    pass


async def claim(session):
    lease = uuid4()
    return await fetch_one(
        session,
        """WITH candidate AS (
        SELECT id FROM report_runs WHERE status='QUEUED' OR (status='GENERATING' AND lease_until<now())
        ORDER BY created_at,id LIMIT 1 FOR UPDATE SKIP LOCKED)
        UPDATE report_runs r SET status='GENERATING',attempts=attempts+1,lease_id=:lease,
          lease_until=now()+:ttl*interval '1 second',progress=1
        FROM candidate c WHERE r.id=c.id RETURNING r.*""",
        dict(lease=lease, ttl=LEASE),
    )


def ticket(row):
    return dict(tenant=row["tenant_id"], id=row["id"], lease=row["lease_id"])


async def refresh(session, row, progress):
    current = await fetch_one(
        session,
        """UPDATE report_runs SET progress=:progress,lease_until=now()+:ttl*interval '1 second'
          WHERE tenant_id=:tenant AND id=:id AND status='GENERATING' AND lease_id=:lease AND lease_until>now()
          RETURNING id""",
        dict(ticket(row), ttl=LEASE, progress=progress),
    )
    if not current:
        raise LeaseLost()


async def verify(session, row):
    ctx = await access(session, row["tenant_id"], row["actor_id"])
    if not ctx.manage or (row["destination_ids"] and not ctx.metrics):
        raise AppError(403, "REPORT_ACCESS_CHANGED", "The generating account lost access.")
    template, sources = await authorize_run(session, ctx, row)
    return ctx, template, sources


async def finish(session, row, result, artifacts):
    await refresh(session, row, 99)
    await verify(session, row)
    status = "PARTIAL" if result["issues"] else "COMPLETED"
    if (
        set(artifacts) != {"pdf", "csv"}
        or not artifacts["pdf"].startswith(b"%PDF-")
        or not artifacts["pdf"].rstrip().endswith(b"%%EOF")
    ):
        raise AppError(503, "REPORT_RENDER_FAILED", "The report renderer did not finish.")
    for fmt, content in artifacts.items():
        await execute(
            session,
            """INSERT INTO report_artifacts(tenant_id,run_id,format,content,sha256,expires_at)
            VALUES(:tenant,:id,:fmt,:data,:sha,now()+interval '30 days')""",
            dict(ticket(row), fmt=fmt, data=content, sha=hashlib.sha256(content).hexdigest()),
        )
    await execute(
        session,
        """UPDATE report_runs SET status=:status,lease_id=NULL,lease_until=NULL,progress=100,
            coverage=CAST(:coverage AS jsonb),issues=CAST(:issues AS jsonb),finished_at=now()
            WHERE tenant_id=:tenant AND id=:id AND lease_id=:lease""",
        dict(ticket(row), status=status, coverage=jsonb(result["coverage"]), issues=jsonb(result["issues"])),
    )
    if row["schedule_id"] and status == "COMPLETED":
        await execute(
            session,
            """UPDATE report_schedules SET last_success_at=now()
            WHERE tenant_id=:tenant AND id=:schedule AND revision=:revision""",
            dict(tenant=row["tenant_id"], schedule=row["schedule_id"], revision=row["schedule_revision"]),
        )
    if row["destination_ids"]:
        await enqueue_report(
            session,
            row["tenant_id"],
            row["destination_ids"],
            dict(
                event="report." + status.lower(),
                status=status,
                template_id=row["template_id"],
                run_id=row["id"],
                version=row["version"],
            ),
        )


def combine(blocks, period, *, sample):
    combined = summarize_coverage([b["coverage"] for b in blocks])
    groups = [b.get("_coverage_spans") for b in blocks if b["coverage"]["required_sources"]]
    spans = common_spans(groups)
    if spans is not None:
        combined["time_fraction"], combined["longest_gap_ms"] = coverage(spans, period)
    public_blocks = [{k: v for k, v in b.items() if k != "_coverage_spans"} for b in blocks]
    return dict(
        sample=sample,
        range=period.payload(),
        blocks=public_blocks,
        issues=[i for b in blocks for i in b["issues"]],
        coverage=combined,
    )


def check_capacity():
    disk = disk_stats(get_settings().data_dir)
    if disk and disk["pressure"] == "CRITICAL":
        raise AppError(503, "REPORT_STORAGE_CRITICAL", "Report generation paused at 95% disk usage.")


async def generate(row, pool):
    check_capacity()
    async with session_factory()() as session:
        ctx, template, sources = await verify(session, row)
    period = Period.model_validate(row["snapshot"]["range"])
    blocks = []
    remaining = MAX_READINGS
    for i, block in enumerate(template.blocks):
        async with session_factory().begin() as session:
            await refresh(session, row, 1 + int(80 * i / len(template.blocks)))
        async with session_factory()() as session:
            result, count = await evaluate_block(
                session, ctx, block, period, sources, sample=False, remaining=remaining
            )
        blocks.append(result)
        remaining -= count
        if sum(len(b["rows"]) for b in blocks) > MAX_ROWS:
            raise AppError(413, "REPORT_LIMIT", "Reduce the number of output rows.")
    result = combine(blocks, period, sample=False)
    if not any(b["rows"] for b in blocks):
        raise AppError(422, "NO_REPORT_DATA", "No usable historical observations were available.")
    async with session_factory().begin() as session:
        await refresh(session, row, 85)
        await verify(session, row)
    payload = dict(template.payload(), id=str(row["template_id"]), revision=row["template_revision"])
    run = dict(id=str(row["id"]), version=row["version"], state="PARTIAL" if result["issues"] else "COMPLETED")
    artifacts = await asyncio.get_running_loop().run_in_executor(pool, render, payload, run, result)
    check_capacity()
    async with session_factory().begin() as session:
        await finish(session, row, result, artifacts)


async def fail(session, row, code):
    messages = {
        "REPORT_STORAGE_CRITICAL": "Data storage is at least 95% full. Free space before regenerating the report.",
        "REPORT_STORAGE_FULL": "Report storage is full. Free space and regenerate the report.",
        "REPORT_STORAGE_DENIED": "Report storage rejected the write. Check permissions and regenerate.",
        "REPORT_TIMEOUT": "A history read or render exceeded the job time limit. Narrow the window or retry.",
    }
    problems = [
        dict(
            block_id=row["snapshot"]["template"]["blocks"][0]["id"],
            source_id=None,
            code=code,
            message=messages.get(code, "Report could not be published. Check source permissions, history and size limits."),
        )
    ]
    await execute(
        session,
        """UPDATE report_runs SET status='FAILED',lease_id=NULL,lease_until=NULL,
         finished_at=now(),issues=CAST(:issues AS jsonb) WHERE tenant_id=:tenant AND id=:id AND lease_id=:lease""",
        dict(ticket(row), issues=jsonb(problems)),
    )


async def process(pool):
    async with session_factory().begin() as session:
        row = await claim(session)
    if not row:
        return False
    try:
        if row["attempts"] > 3:
            raise AppError(503, "REPORT_LEASE_EXPIRED", "Too many abandoned attempts.")
        async with asyncio.timeout(MAX_SECONDS):
            await generate(row, pool)
    except LeaseLost:
        return True
    except Exception as exc:
        code = (
            exc.code
            if isinstance(exc, AppError)
            else "REPORT_TIMEOUT"
            if isinstance(exc, TimeoutError)
            else "REPORT_STORAGE_FULL"
            if isinstance(exc, OSError) and exc.errno in {errno.ENOSPC, errno.EDQUOT}
            else "REPORT_STORAGE_DENIED"
            if isinstance(exc, PermissionError)
            else "REPORT_FAILED"
        )
        logger.warning("Report %s failed with %s (%s)", row["id"], code, type(exc).__name__)
        async with session_factory().begin() as session:
            await fail(session, row, code)
    return True


async def _expire_artifacts(session):
    # The managed role may delete expired artifacts but cannot update immutable
    # content. FOR UPDATE would require UPDATE even on an empty table. DELETE
    # takes its own row locks. Bound waits and recheck expiry on the target.
    await execute(session, "SET LOCAL lock_timeout = '250ms'", {})
    await execute(
        session,
        """DELETE FROM report_artifacts WHERE expires_at<=now() AND (tenant_id,run_id,format) IN
        (SELECT tenant_id,run_id,format FROM report_artifacts WHERE expires_at<=now()
            ORDER BY expires_at,tenant_id,run_id,format LIMIT 16)""",
        {},
    )


async def run_reports():
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="report-render")
    loop = asyncio.get_running_loop()
    next_cleanup = 0
    try:
        while True:
            try:
                async with session_factory().begin() as session:
                    await run_due(session, datetime.now(UTC))
            except (SQLAlchemyError, AppError, ValueError) as exc:
                logger.warning("Report schedule deferred (%s)", type(exc).__name__)
            # Retention failure must neither undo a scheduled run nor spin on
            # every idle poll. The background leader owns the periodic sweep.
            if loop.time() >= next_cleanup:
                next_cleanup = loop.time() + 60
                try:
                    async with session_factory().begin() as session:
                        await _expire_artifacts(session)
                except SQLAlchemyError as exc:
                    logger.warning("Report artifact cleanup deferred (%s)", type(exc).__name__)
            try:
                busy = await process(pool)
            except SQLAlchemyError as exc:
                logger.warning("Report worker unavailable (%s)", type(exc).__name__)
                busy = False
            await asyncio.sleep(0.25 if busy else 3)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
