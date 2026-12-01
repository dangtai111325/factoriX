"""Unit tests for PostgresExplorerService metadata filtering and FK/index hydration."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from factorix.modules.postgres_explorer import PostgresExplorerService


@pytest.mark.asyncio
async def test_list_relationships_filters_sensitive_tables() -> None:
    svc = PostgresExplorerService()
    session = AsyncMock()
    session.info = {"fx_pg_explorer_read_only": True, "fx_pg_explorer_role": True}

    real_fk_rows = [
        {
            "constraint_name": "fk_signals_conn",
            "from_table": "signals",
            "from_column": "connection_id",
            "to_table": "connections",
            "to_column": "id",
        },
        {
            "constraint_name": "fk_secret_tenant",
            "from_table": "secret_store",
            "from_column": "tenant_id",
            "to_table": "tenants",
            "to_column": "id",
        },
    ]
    cols_rows = [
        {"table_name": "admin_accounts", "column_name": "tenant_id"},
        {"table_name": "dashboards", "column_name": "tenant_id"},
    ]
    tables_rows = [
        {"table_name": "connections"},
        {"table_name": "signals"},
        {"table_name": "tenants"},
        {"table_name": "dashboards"},
        {"table_name": "secret_store"},
        {"table_name": "admin_accounts"},
    ]

    with patch(
        "factorix.modules.postgres_explorer._ro_fetch_all",
        new=AsyncMock(side_effect=[real_fk_rows, cols_rows, tables_rows]),
    ):
        rels = await svc.list_relationships(session, "public")

    names = {r["constraint_name"] for r in rels}
    assert "fk_signals_conn" in names
    assert "inferred_dashboards_tenant_id" in names
    assert "fk_secret_tenant" not in names
    assert "inferred_admin_accounts_tenant_id" not in names


@pytest.mark.asyncio
async def test_get_table_details_populates_fks_and_index_columns() -> None:
    svc = PostgresExplorerService()
    session = AsyncMock()
    session.info = {"fx_pg_explorer_read_only": True, "fx_pg_explorer_role": True}

    col_rows = [
        {
            "column_name": "id",
            "data_type": "uuid",
            "is_nullable": "NO",
            "column_default": None,
            "character_maximum_length": None,
        },
        {
            "column_name": "connection_id",
            "data_type": "uuid",
            "is_nullable": "NO",
            "column_default": None,
            "character_maximum_length": None,
        },
    ]
    pk_rows = [{"column_name": "id"}]
    fk_rows = [
        {
            "column_name": "connection_id",
            "foreign_table": "connections",
            "foreign_column": "id",
        }
    ]
    idx_rows = [
        {
            "index_name": "signals_pkey",
            "is_unique": True,
            "is_primary": True,
            "index_definition": "CREATE UNIQUE INDEX signals_pkey ON public.signals USING btree (id)",
            "index_columns": ["id"],
        }
    ]

    with patch(
        "factorix.modules.postgres_explorer._ro_fetch_all",
        new=AsyncMock(side_effect=[col_rows, pk_rows, fk_rows, idx_rows]),
    ):
        detail = await svc.get_table_details(session, "signals", "public")

    assert detail is not None
    by_col = {c["column_name"]: c for c in detail["columns"]}
    assert by_col["id"]["is_primary_key"] is True
    assert by_col["connection_id"]["is_foreign_key"] is True
    assert by_col["connection_id"]["foreign_table"] == "connections"
    assert by_col["connection_id"]["foreign_column"] == "id"
    assert detail["indexes"][0]["columns"] == ["id"]
