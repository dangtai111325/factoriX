"""Ledger batches do not estimate backlog or reuse another scope's snapshot."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from factorix.application.replication.ledger_batches import (
    INTEREST_SECONDS, MAX_RETAINED_GROUPS, RECONCILE_SECONDS, SHARE_SECONDS, LedgerBatches, LedgerScope,
)
from factorix.platform.errors import AppError


def _scope():
    return LedgerScope(uuid4(), str(uuid4()), "CENTER", 1)


def _rows(n=1):
    return {"role": "CENTER", "stream_counts": [
        {"origin_installation_id": "origin", "stream_generation": "generation", "stream_kind": "operational",
         "source_epoch": 1, "state": "RECEIVED", "cnt": n}
    ], "checkpoints": []}


@pytest.mark.asyncio
async def test_burst_waiters_own_no_session_and_shutdown_cancels_detached_work():
    scope = _scope()
    started, finish = asyncio.Event(), asyncio.Event()
    calls = []

    async def reader(key):
        calls.append(key)
        started.set()
        await finish.wait()
        return _rows()

    batches = LedgerBatches(reader=reader)
    waiting = [asyncio.create_task(batches.read(scope)) for _ in range(5)]
    await started.wait()
    waiting[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting[0]
    finish.set()
    assert await asyncio.gather(*waiting[1:]) == [_rows()] * 4
    assert calls == [scope]
    started.clear()
    finish.clear()
    pending = asyncio.create_task(batches.read(replace(scope, version=2)))
    await started.wait()
    await batches.close()
    with pytest.raises(asyncio.CancelledError):
        await pending
    with pytest.raises(AppError):
        await batches.read(scope)


@pytest.mark.asyncio
async def test_expiry_scope_change_and_failed_recount_never_return_stale_data():
    now, calls = 0, []

    async def reader(key):
        calls.append(key)
        if len(calls) == 2:
            raise SQLAlchemyError("fixture")
        return _rows(len(calls))

    batches = LedgerBatches(reader=reader, clock=lambda: now)
    scope = _scope()
    assert await batches.read(scope) == _rows(1)
    assert await batches.read(scope) == _rows(1)
    now = SHARE_SECONDS
    with pytest.raises(AppError) as exc:
        await batches.read(scope)
    assert exc.value.status == 503 and exc.value.retryable
    assert await batches.read(scope) == _rows(3)
    for i, other in enumerate((replace(scope, role="EDGE"), replace(scope, tenant=uuid4()),
                               replace(scope, installation=str(uuid4())), replace(scope, version=2)), 4):
        assert await batches.read(other) == _rows(i)
    await batches.close()


@pytest.mark.asyncio
async def test_reconciliation_is_demand_driven_and_uses_explicit_group_counts():
    scope = _scope()
    now, calls = 0, []

    async def reader(key):
        calls.append(key)
        return _rows(len(calls))

    batches = LedgerBatches(reader=reader, clock=lambda: now)
    batches.reconcile(scope.tenant, _rows())
    await asyncio.sleep(0)
    assert not calls
    assert await batches.read(scope) == _rows(1)
    batches.reconcile(scope.tenant, _rows(2))
    assert await batches.read(scope) == _rows(2)  # observed drift invalidates the 5-second batch
    now = RECONCILE_SECONDS
    batches.reconcile(scope.tenant, _rows(2))
    batches.reconcile(uuid4(), _rows(3))
    await asyncio.sleep(0)
    assert len(calls) == 2
    different_epoch = _rows(2)
    different_epoch["stream_counts"][0]["source_epoch"] = 2
    for _ in range(5):
        batches.reconcile(scope.tenant, different_epoch)
    await asyncio.sleep(0)
    assert len(calls) == 3
    assert await batches.read(scope) == _rows(3)
    now += INTEREST_SECONDS
    batches.reconcile(scope.tenant, _rows(4))
    await asyncio.sleep(0)
    assert len(calls) == 3
    await batches.close()


@pytest.mark.asyncio
async def test_large_batch_is_complete_but_not_retained_after_response():
    calls = []
    scope = _scope()

    async def reader(key):
        calls.append(key)
        result = _rows()
        result["checkpoints"] = [{}] * MAX_RETAINED_GROUPS
        return result

    batches = LedgerBatches(reader=reader)
    for _ in range(2):
        result = await batches.read(scope)
        assert len(result["checkpoints"]) == MAX_RETAINED_GROUPS
        assert len(result["stream_counts"]) == 1
    assert calls == [scope, scope]
    await batches.close()
