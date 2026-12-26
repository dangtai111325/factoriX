"""Application identities and read-only object grants for external clients."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from factorix.platform.errors import AppError

_PERMISSIONS = {
    "asset": frozenset({"assets.read", "monitoring.read", "alarms.read"}),
    "signal": frozenset({"signals.read", "values.read", "history.read", "alarms.read"}),
    "model": frozenset({"models.read"}),
    "model_field": frozenset({"models.read", "values.read", "history.read", "alarms.read"}),
    "dashboard": frozenset({"dashboards.read"}),
    "report": frozenset({"reports.read", "reports.download"}),
}
READ_PERMISSIONS = frozenset().union(*_PERMISSIONS.values())


def invalid_scope() -> AppError:
    return AppError(422, "INVALID_INTEGRATION_SCOPE", "Invalid integration permissions or source grants.")


@dataclass(frozen=True, slots=True)
class Grant:
    """Use original IDs and canonical field paths, never display codes or Center mount IDs."""

    origin_id: UUID
    source_kind: str
    source_id: UUID
    field_path: str | None = None
    include_descendants: bool = False
    origin_tenant_id: UUID | None = None
    origin_epoch: int | None = None
    field_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.origin_id, UUID) or not isinstance(self.source_id, UUID):
            raise invalid_scope()
        if not isinstance(self.source_kind, str) or self.source_kind not in _PERMISSIONS:
            raise invalid_scope()
        if type(self.include_descendants) is not bool or (self.include_descendants and self.source_kind != "asset"):
            raise invalid_scope()
        if self.source_kind == "model_field":
            if not isinstance(self.field_id, str) or not self.field_id.strip() or len(self.field_id) > 512:
                raise invalid_scope()
            if self.field_id != self.field_id.strip() or not self.field_id.isprintable():
                raise invalid_scope()
            path = self.field_path
            if not isinstance(path, str) or not path or path != path.strip() or len(path) > 512:
                raise invalid_scope()
            if any(not part for part in path.split("/")) or any(ord(char) < 32 for char in path):
                raise invalid_scope()
        elif self.field_path is not None or self.field_id is not None:
            raise invalid_scope()
        if self.origin_tenant_id is not None or self.origin_epoch is not None:
            if not isinstance(self.origin_tenant_id, UUID) or type(self.origin_epoch) is not int or self.origin_epoch < 1:
                raise invalid_scope()

    def to_dict(self) -> dict:
        return {name: str(value) if isinstance(value, UUID) else value for name, value in asdict(self).items()}

    @classmethod
    def from_dict(cls, data: dict) -> Grant:
        if not isinstance(data, dict):
            raise invalid_scope()
        values = data.copy()
        try:
            for name in ("origin_id", "source_id", "origin_tenant_id"):
                if values.get(name) is not None:
                    values[name] = UUID(values[name])
            return cls(**values)
        except (TypeError, ValueError, AttributeError):
            raise invalid_scope() from None

    def valid_for(self, installation_id: UUID) -> bool:
        return (self.origin_id == installation_id) == (self.origin_tenant_id is None)


@dataclass(frozen=True, slots=True)
class Scope:
    permissions: frozenset[str]
    grants: frozenset[Grant]

    def __post_init__(self) -> None:
        if not isinstance(self.permissions, frozenset) or not self.permissions or not self.permissions <= READ_PERMISSIONS:
            raise invalid_scope()
        if not isinstance(self.grants, frozenset) or not self.grants or not all(isinstance(g, Grant) for g in self.grants):
            raise invalid_scope()

    def to_dict(self) -> dict:
        grants = sorted((grant.to_dict() for grant in self.grants), key=lambda g: (
            g["origin_id"], g["origin_tenant_id"] or "", g["origin_epoch"] or 0, g["source_kind"],
            g["source_id"], g["field_id"] or "", g["field_path"] or "", g["include_descendants"],
        ))
        return {"permissions": sorted(self.permissions), "grants": grants}

    @classmethod
    def from_dict(cls, data: dict) -> Scope:
        if not isinstance(data, dict) or data.keys() != {"permissions", "grants"}:
            raise invalid_scope()
        if not isinstance(data["permissions"], list) or not isinstance(data["grants"], list):
            raise invalid_scope()
        if not all(isinstance(permission, str) for permission in data["permissions"]):
            raise invalid_scope()
        return cls(frozenset(data["permissions"]), frozenset(Grant.from_dict(g) for g in data["grants"]))

    def validate_for(self, installation_id: UUID) -> None:
        if not all(grant.valid_for(installation_id) for grant in self.grants):
            raise invalid_scope()


@dataclass(frozen=True, slots=True)
class Application:
    id: UUID
    tenant_id: UUID
    installation_id: UUID
    name: str
    description: str
    enabled: bool
    scope_revision: int
    scope: Scope


@dataclass(frozen=True, slots=True)
class Credential:
    id: UUID
    application_id: UUID
    verifier: str = field(repr=False)
    issued_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None

    @property
    def prefix(self) -> str:
        return f"fx_app_{self.id.hex}"


@dataclass(frozen=True, slots=True)
class IssuedKey:
    """Transient response only. Never pass this object to a repository or audit writer."""

    application_id: UUID
    key_id: UUID
    prefix: str
    expires_at: datetime
    token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Principal:
    application_id: UUID
    key_id: UUID
    tenant_id: UUID
    installation_id: UUID
    scope_revision: int


@dataclass(frozen=True, slots=True)
class Target:
    """Fresh server-resolved facts. Ancestors are original asset IDs within this origin."""

    grant: Grant
    tenant_id: UUID
    installation_id: UUID
    active: bool = False
    shared: bool = False
    export_allowed: bool = False
    ancestors: frozenset[UUID] = frozenset()
    published: bool = False
    dependencies_allowed: bool = False
    aggregate_export_allowed: bool = False

    def allowed_by(self, app: Application, permission: str) -> bool:
        source = self.grant
        if (
            app.tenant_id != self.tenant_id or app.installation_id != self.installation_id
            or not source.valid_for(self.installation_id) or source.include_descendants
            or self.active is not True or self.shared is not True or self.export_allowed is not True
            or permission not in app.scope.permissions or permission not in _PERMISSIONS[source.source_kind]
        ):
            return False
        if source.source_kind in {"model", "model_field", "dashboard", "report"} and self.published is not True:
            return False
        if source.source_kind in {"model", "model_field"} and self.dependencies_allowed is not True:
            # An explicit aggregate exception can disclose only the named result, never its inputs.
            return (
                source.source_kind == "model_field" and permission == "values.read"
                and self.aggregate_export_allowed is True and source in app.scope.grants
            )
        if source.source_kind in {"report", "dashboard"} and self.dependencies_allowed is not True:
            return False
        if source in app.scope.grants:
            return True
        if source.source_kind not in {"asset", "signal", "model", "model_field"}:
            return False
        return any(
            Grant(source.origin_id, "asset", ancestor, include_descendants=True,
                  origin_tenant_id=source.origin_tenant_id, origin_epoch=source.origin_epoch) in app.scope.grants
            for ancestor in self.ancestors
        )


class AccessRepository(Protocol):
    """One transaction per operation, with consistent reads of the key and current application.

    Scope writes compare the expected revision. Disabling atomically revokes all keys.
    Rotation atomically retires the unexpired old key and inserts the replacement.
    Mutations return False on a concurrent change or mismatched ownership.
    """

    async def get_application(self, application_id: UUID) -> Application | None: ...
    async def get_credential(self, key_id: UUID) -> Credential | None: ...
    async def create(self, application: Application, credential: Credential) -> None: ...
    async def update_scope(self, application: Application, expected_revision: int) -> bool: ...
    async def set_enabled(self, application: Application, expected_revision: int) -> bool: ...
    async def issue(self, credential: Credential, expected_revision: int) -> bool: ...
    async def rotate(self, credential: Credential, old_key_id: UUID, expected_revision: int, now: datetime) -> bool: ...
    async def revoke(self, application_id: UUID, key_id: UUID, now: datetime) -> bool: ...
    async def mark_used(self, key_id: UUID, now: datetime) -> None: ...
