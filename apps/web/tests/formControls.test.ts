import { test } from 'node:test';
import assert from 'node:assert/strict';
import { TextInput, Select, Checkbox, Radio } from '../src/components/common/FormControls';

test('shared controls preserve native input semantics and console classes', () => {
  const input = TextInput({ type: 'datetime-local', 'aria-label': 'Time' });
  assert.equal(input.type, 'input');
  assert.equal(input.props.type, 'datetime-local');
  assert.match(input.props.className, /fx-input/);
  const select = Select({ controlSize: 'compact' });
  assert.equal(select.type, 'select');
  assert.match(select.props.className, /fx-control-compact/);
  for (const [component, type] of [[Checkbox, 'checkbox'], [Radio, 'radio']] as const) {
    const element = component({ 'aria-label': type });
    assert.equal(element.props.type, type);
    assert.match(element.props.className, /fx-choice/);
  }
});
