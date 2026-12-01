"""Phase A4 safety guards (R2-E §4): acquisition-mode defaults, edge-sync gone, revert_to_zero unreachable."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from factorix.platform.errors import AppError

REPO = Path(__file__).resolve().parents[4]

EDGE_SYNC_CALLS = [
    ("POST", "/api/v1/edge-sync/enroll", {}),  # invalid body: the guard must answer before validation
    ("POST", "/api/v1/edge-sync/heartbeat", {"x": 1}),
    ("GET", "/api/v1/edge-sync/config", None),
    ("POST", "/api/v1/edge-sync/ack", {"revision": 1, "state": "ACTIVE"}),
    ("GET", "/api/v1/edge-sync/secrets/00000000-0000-0000-0000-000000000001", None),
    ("POST", "/api/v1/edge-sync/observations", {"observations": []}),
    ("GET", "/api/v1/edge-sync/commands", None),
    ("POST", "/api/v1/edge-sync/commands/00000000-0000-0000-0000-000000000001", {"status": "PASSED"}),
]


@pytest.fixture()
def app_in_mode(monkeypatch: pytest.MonkeyPatch):
    from factorix.transport import app as A

    touched: list[str] = []

    async def no_db():
        touched.append("db_session")
        yield SimpleNamespace()

    async def edge_principal(_session: Any, _token: Any) -> Any:
        raise AppError(401, "EDGE_UNAUTHORIZED", "No edge credential.")

    def set_mode(mode: str):
        monkeypatch.setattr(A, "settings", SimpleNamespace(collector_mode=mode, appliance=True, data_key="x" * 44, web_origin="http://localhost"))
        return A

    monkeypatch.setitem(A.app.dependency_overrides, A.db_session, no_db)
    yield set_mode, touched


@pytest.mark.parametrize(("method", "path", "body"), EDGE_SYNC_CALLS, ids=[c[1] for c in EDGE_SYNC_CALLS])
async def test_edge_sync_is_gone_in_acquisition_mode(app_in_mode, method: str, path: str, body: Any) -> None:
    set_mode, touched = app_in_mode
    A = set_mode("acquisition")
    async with AsyncClient(transport=ASGITransport(app=A.app), base_url="http://test") as client:
        response = await client.request(method, path, json=body, headers={"authorization": "Bearer stolen"})
    assert response.status_code == 410
    assert response.json()["error"]["code"] == "EDGE_SYNC_DISABLED"
    assert touched == [], "the guard must answer before a database session is opened"


@pytest.mark.parametrize(("method", "path", "body"), EDGE_SYNC_CALLS, ids=[c[1] for c in EDGE_SYNC_CALLS])
async def test_edge_sync_is_gone_even_with_legacy_edge_flag(app_in_mode, method: str, path: str, body: Any) -> None:
    """P0.03: setting legacy FACTORIX_COLLECTOR_MODE=edge must NEVER re-enable /api/v1/edge-sync/*."""
    set_mode, touched = app_in_mode
    A = set_mode("edge")
    async with AsyncClient(transport=ASGITransport(app=A.app), base_url="http://test") as client:
        response = await client.request(method, path, json=body)
    assert response.status_code == 410
    assert response.json()["error"]["code"] == "EDGE_SYNC_DISABLED"
    assert touched == []


async def test_revert_to_zero_raises_before_touching_the_database() -> None:
    from factorix.modules import identity

    class Untouchable:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"revert_to_zero touched session.{name}")

    with pytest.raises(AppError) as exc:
        await identity.revert_to_zero(Untouchable())  # type: ignore[arg-type]
    assert exc.value.status == 410 and exc.value.code == "ENDPOINT_GONE"


def test_no_truncate_cascade_left_in_identity() -> None:
    src = (REPO / "apps" / "center" / "src" / "factorix" / "modules" / "identity.py").read_text(encoding="utf-8")
    # Executable SQL only (the docstring explains what the former body did).
    assert 'f"TRUNCATE' not in src and "TRUNCATE TABLE {" not in src


def test_image_and_compose_default_to_acquisition_mode() -> None:
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^\s*FACTORIX_COLLECTOR_MODE=acquisition\s*\\?\s*$", dockerfile, re.M)
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    # Default acquisition; edge stays selectable through the project .env / shell for a deliberate rollback.
    assert "FACTORIX_COLLECTOR_MODE=${FACTORIX_COLLECTOR_MODE:-acquisition}" in compose


def test_entrypoint_and_settings_default_to_acquisition_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """CT-14 (B-10): the bare image, the supervisor script and the Settings model agree on acquisition."""
    from factorix.platform.settings import Settings

    entrypoint = (REPO / "infrastructure" / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'MODE="${FACTORIX_COLLECTOR_MODE:-acquisition}"' in entrypoint
    assert ":-edge}" not in entrypoint
    assert "factorix_edge daemon is retired" in entrypoint
    # Acquisition without its broker / time-series DSN refuses to start (no silent fallback to Edge).
    assert "refusing unsafe startup" in entrypoint
    assert Settings.model_fields["collector_mode"].default == "acquisition"
    # The explicit override keeps working (deliberate rollback to the legacy Edge path).
    monkeypatch.setenv("FACTORIX_COLLECTOR_MODE", "edge")
    assert Settings().collector_mode == "edge"


def _compose_images(path: Path) -> dict[str, str]:
    """``{image name: tag}`` of a compose file (no YAML dependency needed for these flat files)."""
    out: dict[str, str] = {}
    for m in re.finditer(r"^\s*image:\s*([^\s#]+)", path.read_text(encoding="utf-8"), re.M):
        name, _, tag = m.group(1).rpartition(":")
        out[name] = tag
    return out


def test_test_stack_uses_production_images() -> None:
    """CT-15 (B-10): the isolated test stack runs the same infrastructure images as production."""
    prod = _compose_images(REPO / "docker-compose.yml")
    test = _compose_images(REPO / "docker-compose.test.yml")
    for image in ("postgres", "rabbitmq", "tdengine/tsdb"):
        assert image in prod, image
        assert test.get(image) == prod[image], (image, test.get(image), prod[image])
    assert "tdengine/tdengine" not in test


def test_settings_carry_no_personal_mail_defaults() -> None:
    from factorix.platform.settings import Settings

    for name in ("smtp_user", "smtp_from", "smtp_password"):
        assert Settings.model_fields[name].default == "", name
