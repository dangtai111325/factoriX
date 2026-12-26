import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from factorix.application.integration_access import Grant, IntegrationAccess, Scope, Target
from factorix.platform.errors import AppError
from factorix.platform.security import hash_token, new_token

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)
EXPIRY = NOW + timedelta(days=1)
TENANT, CENTER, EDGE, EDGE_TENANT = (uuid4() for _ in range(4))
SIGNAL = Grant(EDGE, "signal", uuid4(), origin_tenant_id=EDGE_TENANT, origin_epoch=1)
SCOPE = Scope(frozenset({"values.read"}), frozenset({SIGNAL}))
TARGET = Target(SIGNAL, TENANT, CENTER, active=True, shared=True, export_allowed=True)


class MemoryRepository:
    def __init__(self):
        self.apps = {}
        self.keys = {}

    async def get_application(self, application_id):
        return self.apps.get(application_id)

    async def get_credential(self, key_id):
        return self.keys.get(key_id)

    async def create(self, application, credential):
        self.apps[application.id] = application
        self.keys[credential.id] = credential

    async def update_scope(self, application, expected_revision):
        if self.apps[application.id].scope_revision != expected_revision:
            return False
        self.apps[application.id] = application
        return True

    async def set_enabled(self, application, expected_revision):
        if not await self.update_scope(application, expected_revision):
            return False
        if not application.enabled:
            for key in self.keys.values():
                if key.application_id == application.id and key.revoked_at is None:
                    await self.revoke(application.id, key.id, NOW)
        return True

    async def issue(self, credential, expected_revision):
        app = self.apps[credential.application_id]
        if not app.enabled or app.scope_revision != expected_revision:
            return False
        self.keys[credential.id] = credential
        return True

    async def rotate(self, credential, old_key_id, expected_revision, now):
        if self.apps[credential.application_id].scope_revision != expected_revision:
            return False
        if self.keys[old_key_id].expires_at <= now or not await self.revoke(credential.application_id, old_key_id, now):
            return False
        self.keys[credential.id] = credential
        return True

    async def revoke(self, application_id, key_id, now):
        key = self.keys.get(key_id)
        if not key or key.application_id != application_id or key.revoked_at is not None:
            return False
        self.keys[key_id] = replace(key, revoked_at=now)
        return True

    async def mark_used(self, key_id, now):
        self.keys[key_id] = replace(self.keys[key_id], last_used_at=now)


@pytest.fixture
def service():
    return IntegrationAccess(MemoryRepository(), TENANT, CENTER, lambda: NOW)


@pytest.mark.asyncio
async def test_issue_only_returns_secret_once_and_never_logs_it(service):
    issued = await service.create("MES", SCOPE, EXPIRY)
    key = service.repository.keys[issued.key_id]
    assert issued.prefix == key.prefix == "fx_app_" + issued.key_id.hex
    assert key.verifier == hash_token(issued.token)
    assert issued.token not in repr((issued, key, service.repository.apps))
    assert key.verifier not in repr(key)
    assert not hasattr(key, "token")
    principal = await service.authenticate(issued.token)
    assert issued.token not in repr(principal)
    assert service.repository.keys[key.id].last_used_at == NOW
    await service.authorize(principal, "values.read", TARGET)


@pytest.mark.asyncio
async def test_wrong_key_cookie_peer_and_cross_instance_are_indistinguishable(service):
    issued = await service.create("MES", SCOPE, EXPIRY)
    for token in (None, "", new_token(), "Bearer " + issued.token, issued.prefix + "." + new_token(),
                  issued.token + "\n", "fx_app_" + uuid4().hex + "." + new_token()):
        with pytest.raises(AppError) as error:
            await service.authenticate(token)
        assert (error.value.status, error.value.code) == (401, "INTEGRATION_UNAUTHORIZED")
        assert issued.token not in str(error.value)
    for tenant, installation in ((TENANT, uuid4()), (uuid4(), CENTER)):
        other = IntegrationAccess(service.repository, tenant, installation, lambda: NOW)
        with pytest.raises(AppError) as error:
            await other.authenticate(issued.token)
        assert error.value.status == 401
    assert service.repository.keys[issued.key_id].last_used_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize("expiry", [NOW, NOW - timedelta(seconds=1), EXPIRY.replace(tzinfo=None)])
async def test_invalid_expiry_never_writes(service, expiry):
    with pytest.raises(AppError) as error:
        await service.create("MES", SCOPE, expiry)
    assert error.value.status == 422
    assert not service.repository.apps


@pytest.mark.asyncio
async def test_expiry_is_exclusive_even_on_existing_connection(service):
    issued = await service.create("MES", SCOPE, EXPIRY)
    principal = await service.authenticate(issued.token)
    service.clock = lambda: EXPIRY
    for check in (service.authenticate(issued.token), service.revalidate(principal)):
        with pytest.raises(AppError) as error:
            await check
        assert error.value.status == 401


@pytest.mark.asyncio
async def test_rotate_and_revoke_are_bound_to_application(service):
    first = await service.create("MES A", SCOPE, EXPIRY)
    second = await service.create("MES B", SCOPE, EXPIRY)
    old = await service.authenticate(first.token)
    with pytest.raises(AppError):
        await service.rotate(first.application_id, second.key_id, EXPIRY)
    with pytest.raises(AppError):
        await service.revoke(first.application_id, second.key_id)
    rotated = await service.rotate(first.application_id, first.key_id, EXPIRY)
    assert rotated.key_id != first.key_id
    with pytest.raises(AppError):
        await service.rotate(first.application_id, first.key_id, EXPIRY)
    with pytest.raises(AppError):
        await service.revalidate(old)
    new = await service.authenticate(rotated.token)
    await service.revoke(first.application_id, rotated.key_id)
    for token in (first.token, rotated.token):
        with pytest.raises(AppError):
            await service.authenticate(token)
    with pytest.raises(AppError):
        await service.revalidate(new)
    await service.authenticate(second.token)


@pytest.mark.asyncio
async def test_disabling_does_not_resurrect_key_on_reenable(service):
    issued = await service.create("MES", SCOPE, EXPIRY)
    principal = await service.authenticate(issued.token)
    extra = await service.issue(issued.application_id, EXPIRY)
    await service.authenticate(extra.token)
    await service.set_enabled(issued.application_id, False)
    with pytest.raises(AppError):
        await service.issue(issued.application_id, EXPIRY)
    with pytest.raises(AppError):
        await service.revalidate(principal)
    await service.set_enabled(issued.application_id, True)
    with pytest.raises(AppError):
        await service.authenticate(issued.token)
    with pytest.raises(AppError):
        await service.authenticate(extra.token)
    fresh = await service.issue(issued.application_id, EXPIRY)
    await service.authenticate(fresh.token)


@pytest.mark.asyncio
async def test_scope_revision_invalidates_principals_and_current_grants_are_enforced(service):
    issued = await service.create("MES", SCOPE, EXPIRY)
    old = await service.authenticate(issued.token)
    scope = Scope(frozenset({"signals.read"}), SCOPE.grants)
    await service.change_scope(issued.application_id, scope)
    with pytest.raises(AppError) as error:
        await service.authorize(old, "values.read", TARGET)
    assert error.value.status == 401
    current = await service.authenticate(issued.token)
    assert current.scope_revision == old.scope_revision + 1
    await service.authorize(current, "signals.read", TARGET)
    for permission in ("values.read", "history.read", "signals.write"):
        with pytest.raises(AppError) as error:
            await service.authorize(current, permission, TARGET)
        assert error.value.status == 403


@pytest.mark.asyncio
async def test_current_source_policy_and_origin_are_intersected(service):
    issued = await service.create("MES", SCOPE, EXPIRY)
    principal = await service.authenticate(issued.token)
    for change in (dict(active=False), dict(shared=False), dict(export_allowed=False),
                   dict(tenant_id=uuid4()), dict(installation_id=uuid4())):
        with pytest.raises(AppError) as error:
            await service.authorize(principal, "values.read", replace(TARGET, **change))
        assert error.value.status == 403
    for change in (dict(origin_id=uuid4()), dict(origin_tenant_id=uuid4()), dict(origin_epoch=2),
                   dict(source_id=uuid4())):
        with pytest.raises(AppError):
            await service.authorize(principal, "values.read", replace(TARGET, grant=replace(SIGNAL, **change)))


@pytest.mark.asyncio
async def test_explicit_descendants_only_within_same_origin(service):
    root = Grant(EDGE, "asset", uuid4(), origin_tenant_id=EDGE_TENANT, origin_epoch=1)
    scope = Scope(SCOPE.permissions, frozenset({root}))
    issued = await service.create("MES", scope, EXPIRY)
    target = replace(TARGET, ancestors=frozenset({root.source_id}))
    principal = await service.authenticate(issued.token)
    with pytest.raises(AppError):
        await service.authorize(principal, "values.read", target)
    await service.change_scope(issued.application_id, replace(scope, grants=frozenset({
        replace(root, include_descendants=True)
    })))
    principal = await service.authenticate(issued.token)
    await service.authorize(principal, "values.read", target)
    with pytest.raises(AppError):
        await service.authorize(principal, "values.read", replace(target, grant=replace(SIGNAL, origin_id=uuid4())))
    with pytest.raises(AppError):
        await service.authorize(principal, "values.read", TARGET)


@pytest.mark.asyncio
async def test_aggregate_exception_only_discloses_one_published_result(service):
    result = Grant(CENTER, "model_field", uuid4(), field_path="total/power", field_id="field-1")
    scope = Scope(frozenset({"models.read", "values.read", "history.read"}), frozenset({result}))
    issued = await service.create("MES", scope, EXPIRY)
    principal = await service.authenticate(issued.token)
    target = replace(TARGET, grant=result, published=True)
    with pytest.raises(AppError):
        await service.authorize(principal, "values.read", target)
    target = replace(target, aggregate_export_allowed=True)
    await service.authorize(principal, "values.read", target)
    for permission in ("models.read", "history.read"):
        with pytest.raises(AppError):
            await service.authorize(principal, permission, target)
    for hidden in (replace(target, published=False), replace(target, grant=replace(result, field_path="total/rate")),
                   replace(target, grant=replace(result, field_id="replaced")), TARGET):
        with pytest.raises(AppError):
            await service.authorize(principal, "values.read", hidden)


@pytest.mark.asyncio
async def test_invalid_scopes_and_malformed_grants_fail_closed(service):
    for permissions in (frozenset(), frozenset({"signals.write"}), frozenset({"*"})):
        with pytest.raises(AppError):
            Scope(permissions, SCOPE.grants)
    with pytest.raises(AppError):
        Scope(SCOPE.permissions, frozenset())
    for change in (dict(source_kind="*"), dict(field_path="a"), dict(include_descendants=True),
                   dict(origin_epoch=None), dict(origin_tenant_id=None)):
        with pytest.raises(AppError):
            replace(SIGNAL, **change)
    with pytest.raises(AppError):
        await service.create("MES", Scope(SCOPE.permissions, frozenset({Grant(EDGE, "signal", uuid4())})), EXPIRY)
    assert not service.repository.apps


def test_scope_json_round_trip_preserves_ids_and_rejects_unknown_keys():
    result = Grant(CENTER, "model_field", uuid4(), field_path="total/power", field_id="field-1")
    scope = Scope(SCOPE.permissions, frozenset({SIGNAL, result}))
    data = json.loads(json.dumps(scope.to_dict()))
    assert Scope.from_dict(data) == scope
    assert Scope.from_dict(data).to_dict() == data
    for bad in ({"scope": "all"}, {**data, "permissions": "values.read"}, {**data, "grants": [None]},
                {**data, "grants": [{**result.to_dict(), "field_id": None}]},
                {**data, "grants": [{**SIGNAL.to_dict(), "extra": True}]}):
        with pytest.raises(AppError):
            Scope.from_dict(bad)
