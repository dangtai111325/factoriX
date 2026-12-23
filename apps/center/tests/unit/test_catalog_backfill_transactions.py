"""Mutation failures cannot silently strand an Edge catalog."""
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from factorix.application.replication import catalog_export
from factorix.platform.errors import AppError


async def test_journal_error_aborts_the_domain_write(monkeypatch):
    session = MagicMock()
    fail = AsyncMock(side_effect=RuntimeError("injected failure"))
    monkeypatch.setattr(catalog_export, "record_catalog_change", fail)
    with pytest.raises(AppError) as caught:
        await catalog_export.emit_catalog_change_safely(
            session, tenant_id=uuid4(), entity_kind="signal", entity_id=uuid4()
        )
    assert caught.value.code == "CATALOG_WRITE_FAILED"
    assert isinstance(caught.value.__cause__, RuntimeError)
    session.commit.assert_not_called()
