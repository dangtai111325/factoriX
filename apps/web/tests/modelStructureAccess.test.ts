import { test } from 'node:test';
import assert from 'node:assert/strict';
import { modelAccess } from '../src/pages/13_DataModels/modelAccess';
import { structureAccess } from '../src/pages/02_FactoryStructure/structureAccess';

const edge = {
  can_execute_owned_models: true, can_manage_local_resources: true,
  can_manage_enterprise_resources: false, can_collect_ot: true,
  can_manage_fleet: false, can_permanent_delete: true,
};
const center = {
  ...edge, can_manage_local_resources: false, can_manage_enterprise_resources: true,
  can_collect_ot: false, can_manage_fleet: true,
};

test('viewers can inspect models and structure on either installation', () => {
  for (const installation of [edge, center]) {
    assert.deepEqual(modelAccess(['metadata.read'], installation), {
      canRead: true, canConfigure: false, canOperate: false, canArchive: false, canDelete: false,
    });
    assert.deepEqual(structureAccess(['metadata.read'], installation), {
      canRead: true, canConfigure: false, canDelete: false, canImport: false,
      canAddData: false, canAttachEdge: false,
    });
  }
});

test('operators can pause or resume models without editing models or resources', () => {
  const permissions = ['metadata.read', 'models.operate'];
  assert.deepEqual(modelAccess(permissions, edge), {
    canRead: true, canConfigure: false, canOperate: true, canArchive: false, canDelete: false,
  });
  assert.equal(structureAccess(permissions, edge).canConfigure, false);
});

test('engineers configure owned models and resources, while OT import is Edge only', () => {
  const permissions = ['metadata.read', 'models.write', 'models.operate', 'config.write'];
  for (const installation of [edge, center]) {
    assert.equal(modelAccess(permissions, installation).canConfigure, true);
    assert.equal(modelAccess(permissions, installation).canOperate, true);
    assert.equal(structureAccess(permissions, installation).canConfigure, true);
    assert.equal(structureAccess(permissions, installation).canAttachEdge, false);
  }
  assert.equal(structureAccess(permissions, edge).canImport, true);
  assert.equal(structureAccess(permissions, edge).canAddData, true);
  assert.equal(structureAccess(permissions, center).canImport, false);
  assert.equal(structureAccess(permissions, center).canAddData, false);
  assert.equal(modelAccess(permissions, { ...edge, can_permanent_delete: false }).canDelete, false);
  assert.equal(structureAccess(permissions, { ...edge, can_permanent_delete: false }).canDelete, false);
});

test('missing permissions and installation capabilities fail closed', () => {
  assert.equal(modelAccess(undefined, edge).canRead, false);
  assert.equal(modelAccess(['models.write', 'models.operate'], edge).canConfigure, false);
  assert.equal(modelAccess(['metadata.read', 'models.write'], { can_execute_owned_models: false }).canConfigure, false);
  assert.equal(modelAccess(['metadata.read', 'models.write'], { can_execute_owned_models: true }).canDelete, false);
  assert.equal(structureAccess(['config.write'], edge).canConfigure, false);
  assert.equal(structureAccess(['metadata.read', 'config.write'], {
    ...edge, can_manage_local_resources: false, can_manage_enterprise_resources: false,
  }).canConfigure, false);
  assert.equal(structureAccess(['metadata.read', 'fleet.write'], center).canAttachEdge, true);
  assert.equal(structureAccess(['metadata.read', 'fleet.write'], edge).canAttachEdge, false);
});

test('only an administrator can archive an owned model independently of permanent deletion', () => {
  const permissions = ['metadata.read', 'models.write'];
  for (const installation of [edge, center]) {
    assert.equal(modelAccess(permissions, installation).canArchive, false);
    const access = modelAccess([...permissions, 'admin.system'], { ...installation, can_permanent_delete: false });
    assert.equal(access.canArchive, true);
    assert.equal(access.canDelete, false);
  }
});
