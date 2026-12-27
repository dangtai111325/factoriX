import { test } from 'node:test';
import assert from 'node:assert/strict';
import { focusMenuItem } from '../src/pages/13_DataModels/ui';

test('floating Actions navigates enabled items in the portal even after the list changes', () => {
  const doc: { activeElement: unknown } = { activeElement: null };
  const button = (label: string) => ({ label, focus() { doc.activeElement = this; } });
  const first = button('View data');
  const last = button('Full screen');
  let items = [first, last];
  const panel = {
    ownerDocument: doc,
    querySelectorAll(selector: string) {
      assert.equal(selector, '[role="menuitem"]:not([disabled])');
      return items;
    },
  } as unknown as HTMLDivElement;
  const move = (key: 'ArrowUp' | 'ArrowDown') => {
    focusMenuItem(panel, key);
    return doc.activeElement;
  };
  assert.equal(move('ArrowDown'), first);
  assert.equal(move('ArrowDown'), last);
  assert.equal(move('ArrowDown'), first);
  assert.equal(move('ArrowUp'), last);
  items = [first];
  assert.equal(move('ArrowUp'), first);
  items = [];
  assert.equal(move('ArrowDown'), first);
});
