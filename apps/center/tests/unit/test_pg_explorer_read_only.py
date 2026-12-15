"""B-14 / OP-19 (R1-35, R1-C P1-14): the PostgreSQL explorer runs every statement in a READ ONLY transaction
behind a SELECT-only allowlist, refuses sensitive tables (403) and offers an exact, bounded row count."""

from __future__ import annotations

from typing import Any

import pytest

from factorix.modules import postgres_explorer as PE
from factorix.platform.errors import AppError

TENANT = "00000000-0000-0000-0000-000000000001"


class _Session:
    """Records statements in order; answers the catalog queries the explorer issues."""

    def __init__(self, *, columns: list[str] | None = None, count: int = 42, fail_count: Exception | None = None,
                 role_usable: bool = True) -> None:
        self.info: dict[str, Any] = {}
        self.sql: list[str] = []
        self.columns = columns if columns is not None else ["id", "name"]
        self.count = count
        self.fail_count = fail_count
        self.role_usable = role_usable


@pytest.fixture()
def wired(monkeypatch: pytest.MonkeyPatch):
    def install(session: _Session) -> _Session:
        async def execute(s: _Session, sql: str, _p: dict[str, Any]) -> None:
            s.sql.append(sql)

        async def fetch_all(s: _Session, sql: str, _p: dict[str, Any]) -> list[dict[str, Any]]:
            s.sql.append(sql)
            if "reltuples" in sql:
                return [{"table_name": "resources", "table_type": "BASE TABLE", "estimated_rows": -1, "column_count": 3},
                        {"table_name": "secret_store", "table_type": "BASE TABLE", "estimated_rows": 2, "column_count": 3}]
            if "information_schema.columns" in sql:
                return [{"table_name": "resources", "column_name": c, "data_type": "text", "is_nullable": "YES", "column_default": None,
                         "character_maximum_length": None, "ordinal_position": i} for i, c in enumerate(s.columns)]
            return []

        async def fetch_one(s: _Session, sql: str, _p: dict[str, Any]) -> dict[str, Any] | None:
            s.sql.append(sql)
            if sql == PE.ROLE_USABLE_SQL:
                assert _p == {"role": PE.EXPLORER_ROLE}
                return {"usable": s.role_usable}
            if s.fail_count is not None and "count(*)" in sql:
                raise s.fail_count
            return {"total": s.count}

        monkeypatch.setattr(PE, "execute", execute)
        monkeypatch.setattr(PE, "fetch_all", fetch_all)
        monkeypatch.setattr(PE, "fetch_one", fetch_one)
        return session

    return install


SET_ROLE = f"SET LOCAL ROLE {PE.EXPLORER_ROLE}"


def _calls(svc: PE.PostgresExplorerService) -> tuple[Any, ...]:
    return (
        lambda s: svc.list_schemas(s),
        lambda s: svc.list_tables(s),
        lambda s: svc.get_table_details(s, table="resources"),
        lambda s: svc.list_relationships(s),
        lambda s: svc.preview_data(s, table="resources", tenant_id=TENANT),
        lambda s: svc.count_rows(s, table="resources", tenant_id=TENANT),
        lambda s: svc.status(s),
    )


async def test_every_explorer_call_runs_read_only_as_the_explorer_role(wired: Any) -> None:
    for call in _calls(PE.PostgresExplorerService()):
        session = wired(_Session())
        await call(session)
        # read-only transaction, then the role, before any catalog or data statement (B-14 / OP-19)
        assert session.sql[:3] == ["SET TRANSACTION READ ONLY", PE.ROLE_USABLE_SQL, SET_ROLE], session.sql[:3]
        assert session.sql.count("SET TRANSACTION READ ONLY") == 1  # once per request transaction
        assert session.sql.count(SET_ROLE) == 1
        assert all(PE._READ_STATEMENT.match(q) or q.startswith("SET ") for q in session.sql)


async def test_without_the_role_the_explorer_falls_back_to_read_only_and_says_so(wired: Any) -> None:
    for call in _calls(PE.PostgresExplorerService()):
        session = wired(_Session(role_usable=False))
        await call(session)
        assert session.sql[:2] == ["SET TRANSACTION READ ONLY", PE.ROLE_USABLE_SQL]
        assert not any(q.startswith("SET LOCAL ROLE") for q in session.sql)
    out = await PE.PostgresExplorerService().status(wired(_Session(role_usable=False)))
    assert out["read_only_transaction"] is True and out["privilege_isolation"] is False and out["role"] is None
    assert "not available" in out["detail"]
    out = await PE.PostgresExplorerService().status(wired(_Session()))
    assert out["privilege_isolation"] is True and out["role"] == PE.EXPLORER_ROLE


class _PgError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(f"sqlstate {sqlstate}")
        self.sqlstate = sqlstate


class _Wrapped(Exception):
    """SQLAlchemy DBAPIError shape: the driver error is ``.orig``."""

    def __init__(self, orig: Exception) -> None:
        super().__init__(str(orig))
        self.orig = orig


async def test_a_table_postgresql_refuses_to_the_role_answers_403(wired: Any) -> None:
    session = wired(_Session(fail_count=_Wrapped(_PgError("42501"))))
    with pytest.raises(AppError) as exc:
        await PE.PostgresExplorerService().count_rows(session, table="resources")
    assert exc.value.status == 403 and exc.value.code == "EXPLORER_NOT_GRANTED"
    # any other database error is not turned into a 403
    with pytest.raises(_Wrapped):
        await PE.PostgresExplorerService().count_rows(wired(_Session(fail_count=_Wrapped(_PgError("XX000")))), table="resources")


def test_the_403_list_and_the_role_grants_share_one_list() -> None:
    from factorix.platform import pg_explorer_role as R

    assert PE.SENSITIVE_TABLES is R.SENSITIVE_TABLES
    for table in R.SENSITIVE_TABLES:
        assert f"'{table}'" in R.READABLE_RELATIONS_SQL  # excluded from the SELECT grants


def test_statement_allowlist_refuses_anything_but_one_select() -> None:
    PE.assert_read_statement("SELECT 1")
    PE.assert_read_statement("  with x as (select 1) select * from x")
    for bad in ("DELETE FROM resources", "UPDATE t SET a = 1", "SELECT 1; DROP TABLE resources", "CREATE TABLE x (a int)", ""):
        with pytest.raises(AppError) as exc:
            PE.assert_read_statement(bad)
        assert exc.value.code == "EXPLORER_STATEMENT_REFUSED"


@pytest.mark.parametrize("table", sorted(PE.SENSITIVE_TABLES))
async def test_sensitive_tables_answer_403_everywhere(wired: Any, table: str) -> None:
    svc = PE.PostgresExplorerService()
    for call in (
        lambda s: svc.preview_data(s, table=table, tenant_id=TENANT),
        lambda s: svc.get_table_details(s, table=table),
        lambda s: svc.count_rows(s, table=table, tenant_id=TENANT),
    ):
        session = wired(_Session())
        with pytest.raises(AppError) as exc:
            await call(session)
        assert exc.value.status == 403 and exc.value.code == "ACCESS_DENIED"
        assert not any("count(*)" in q or "LIMIT" in q for q in session.sql)  # refused before any data read


async def test_list_hides_sensitive_tables_and_reports_unknown_estimates(wired: Any) -> None:
    rows = await PE.PostgresExplorerService().list_tables(wired(_Session()))
    assert [r["name"] for r in rows] == ["resources"]
    assert rows[0]["estimated_rows"] is None  # reltuples = -1: "unknown, never analyzed", never 0


async def test_count_exactly_is_bounded_and_tenant_scoped(wired: Any) -> None:
    session = wired(_Session(columns=["id", "tenant_id", "name"], count=1234))
    out = await PE.PostgresExplorerService().count_rows(session, table="resources", tenant_id=TENANT)
    assert out == {"schema": "public", "table": "resources", "exact_rows": 1234, "tenant_scoped": True,
                   "timeout_ms": PE.COUNT_TIMEOUT_MS}
    assert f"SET LOCAL statement_timeout = {PE.COUNT_TIMEOUT_MS}" in session.sql
    count_sql = next(q for q in session.sql if "count(*)" in q)
    assert count_sql == 'SELECT count(*) AS total FROM "public"."resources" WHERE "tenant_id" = CAST(:tenant_id AS uuid)'
    with pytest.raises(AppError) as exc:
        await PE.PostgresExplorerService().count_rows(wired(_Session(columns=["id", "tenant_id"])), table="resources")
    assert exc.value.code == "TENANT_REQUIRED"


async def test_count_timeout_and_unknown_table(wired: Any) -> None:
    svc = PE.PostgresExplorerService()
    with pytest.raises(AppError) as exc:
        await svc.count_rows(wired(_Session(fail_count=RuntimeError("canceling statement due to statement timeout"))), table="resources")
    assert exc.value.status == 504 and exc.value.code == "COUNT_TIMEOUT" and exc.value.retryable
    with pytest.raises(AppError) as exc:
        await svc.count_rows(wired(_Session(columns=[])), table="nope")
    assert exc.value.status == 404
    with pytest.raises(AppError):
        await svc.count_rows(wired(_Session()), table='x"; DROP TABLE y; --')


async def test_managed_profile_without_role_fails_closed_for_every_explorer_call(wired: Any) -> None:
    svc = PE.PostgresExplorerService(strict=True)
    for call in _calls(svc):
        session = wired(_Session(role_usable=False))
        with pytest.raises(AppError) as exc:
            await call(session)
        assert exc.value.status == 503 and exc.value.code == "EXPLORER_ROLE_REQUIRED"
        assert session.sql[:2] == ["SET TRANSACTION READ ONLY", PE.ROLE_USABLE_SQL]
        assert not any(q.startswith("SET LOCAL ROLE") for q in session.sql)
        assert not any("information_schema" in q or "count(*)" in q or "LIMIT" in q for q in session.sql[2:])


async def test_managed_profile_still_allows_an_explicitly_isolated_session(wired: Any) -> None:
    svc = PE.PostgresExplorerService(strict=True)
    session = wired(_Session(role_usable=True))
    out = await svc.status(session)
    assert out["read_only_transaction"] is True and out["privilege_isolation"] is True
    assert out["role"] == PE.EXPLORER_ROLE
    assert session.sql[:3] == ["SET TRANSACTION READ ONLY", PE.ROLE_USABLE_SQL, SET_ROLE]


async def test_managed_profile_from_settings_fails_closed_without_explicit_strict(
    wired: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factorix.platform import settings as S

    monkeypatch.setenv("FACTORIX_SECURITY_PROFILE", "managed")
    S.get_settings.cache_clear()
    try:
        svc = PE.PostgresExplorerService()
        session = wired(_Session(role_usable=False))
        with pytest.raises(AppError) as exc:
            await svc.list_tables(session)
        assert exc.value.status == 503 and exc.value.code == "EXPLORER_ROLE_REQUIRED"
        assert not any(q.startswith("SET LOCAL ROLE") for q in session.sql)
    finally:
        S.get_settings.cache_clear()


async def test_managed_strict_rejects_cached_unisolated_transaction(wired: Any) -> None:
    session = wired(_Session(role_usable=False))
    session.info.update({PE._RO_FLAG: True, PE._ROLE_FLAG: False})
    with pytest.raises(AppError) as exc:
        await PE.enter_read_only(session, strict=True)
    assert exc.value.status == 503 and exc.value.code == "EXPLORER_ROLE_REQUIRED"
    assert session.sql == []