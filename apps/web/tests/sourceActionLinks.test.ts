import test from 'node:test';
import assert from 'node:assert/strict';
import { canonicalId, modelApiExample, outputSourceLink, sourceApiExample } from '../src/features/integrations/sourceActionLinks';

const point = '12345678-1234-1234-1234-123456789abc';
const model = 'abcdefab-1234-1234-1234-123456789abc';
const capabilities = { latest: true, historical: false, history_modes: [], fidelity: 'none', notes: [] };

test('API examples use the selected serving ID and a client environment variable', () => {
  const example = sourceApiExample(point, 'https://factory.example');
  assert.match(example, new RegExp('/api/integration/v1/points/' + point + '/latest'));
  assert.ok(example.includes('Bearer $FACTORIX_API_KEY'));
  assert.match(modelApiExample(model, 'https://factory.example'), new RegExp('/models/' + model + '/latest'));
  assert.throws(() => sourceApiExample(point + '/../../x', 'https://factory.example'));
  assert.throws(() => modelApiExample('field/path', 'https://factory.example'));
});

test('output links carry the serving point and its kind only when latest is available', () => {
  assert.equal(outputSourceLink({ point_id: point, kind: 'signal', capabilities }),
    '/integrations/outputs?kind=signal&pointId=' + point);
  assert.equal(outputSourceLink({ point_id: point, kind: 'model_field', capabilities }),
    '/integrations/outputs?kind=model_field&pointId=' + point);
  assert.equal(outputSourceLink({ point_id: point, kind: 'signal', capabilities: { ...capabilities, latest: false } }), null);
  assert.equal(outputSourceLink({ point_id: 'origin:field', kind: 'model_field', capabilities }), null);
  assert.equal(canonicalId('x;echo injected'), false);
});
