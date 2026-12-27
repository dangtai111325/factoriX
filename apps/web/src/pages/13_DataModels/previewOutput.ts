import type { JNode } from '../06_AddDataWizard/jsonTree';
import { nodeText, tryParse } from './json';
import { pointerOf } from './spec';
import type { ApiContainerNode, ApiFieldNode, ApiNode, ApiSpec, PreviewField, ValueType } from './types';

const TYPES: Partial<Record<ValueType, string>> = {
  int: 'integer', float: 'number', bool: 'boolean', timestamp: 'string', string: 'string',
};

/** Export only the declared wire shape. Never infer a type from a single sample,
 * or include signal IDs, expressions, current values or connection names. */
export function outputSchema(spec: ApiSpec): string | null {
  if (spec.strict || !spec.root.children.length) return null;
  let invalid = false;
  const describe = (node: ApiNode): Record<string, unknown> => {
    if (node.type === 'field') {
      const type = TYPES[node.value_type];
      if (!type) return {}; // Auto and JSON accept every JSON type, including null.
      return {
        type: [type, 'null'],
        ...(node.value_type === 'timestamp' ? { format: 'date-time' } : {}),
      };
    }
    if (node.type === 'array') {
      const count = node.children.length;
      return {
        type: 'array', minItems: count, maxItems: count,
        ...(count ? { prefixItems: node.children.map(describe) } : {}),
        items: false,
      };
    }
    const keys = node.children.map(item => item.key ?? '');
    if (keys.some(key => !key.trim()) || new Set(keys).size !== keys.length) invalid = true;
    return {
      type: 'object', required: keys, additionalProperties: false,
      properties: Object.fromEntries(node.children.map((item, i) => [keys[i], describe(item)])),
    };
  };
  const root = describe(spec.root);
  return invalid ? null : JSON.stringify({ $schema: 'https://json-schema.org/draft/2020-12/schema', ...root });
}

function declarations(spec: ApiSpec) {
  const fields = new Map<string, ApiFieldNode>();
  function walk(node: ApiContainerNode, path: string) {
    node.children.forEach((child, i) => {
      const pointer = path + pointerOf([node.type === 'array' ? i : child.key ?? '']);
      if (child.type === 'field') fields.set(pointer, child);
      else walk(child, pointer);
    });
  }
  // Strict summaries have evaluator-defined output, independent of editor placeholders.
  if (!spec.strict) walk(spec.root, '');
  return fields;
}

/** Use the ordered result text to preserve integer counters above 2^53.
 * The normal response object has already passed through JSON.parse. */
export function inspectOutput(spec: ApiSpec, body: string | null, fields: PreviewField[]): PreviewField[] {
  const declared = declarations(spec);
  const root = tryParse(body);
  const wanted = new Set(fields.map(f => f.path));
  const nodes = new Map<string, JNode>();
  function collect(node: JNode, path: string) {
    if (wanted.has(path)) {
      nodes.set(path, node);
      return;
    }
    if (node.kind === 'array') node.items.forEach((child, i) => collect(child, path + '/' + i));
    if (node.kind === 'object') node.entries.forEach(([key, child]) => collect(child, path + pointerOf([key])));
  }
  if (root) collect(root, '');
  return fields.map(field => {
    const config = declared.get(field.path);
    const node = nodes.get(field.path);
    const type = node?.kind === 'number' && !/[eE.]/.test(node.raw) ? 'integer' : node?.kind;
    const expected = config && TYPES[config.value_type];
    const compatible = type === 'null' || type === expected || (type === 'integer' && expected === 'number');
    const typeIssue = root && !node ? 'Missing from the output body. Check the field path.'
      : type && expected && !compatible ? `Expected ${expected}, received ${type}. Check the output type.` : null;
    const wideInteger = node?.kind === 'number' && type === 'integer' && !Number.isSafeInteger(node.value);
    const literal = node?.kind === 'object' ? `Object (${node.entries.length} keys)`
      : node?.kind === 'array' ? `Array (${node.items.length} items)`
      : node?.kind === 'number' || node?.kind === 'boolean' ? nodeText(node) : undefined;
    return {
      ...field, literal, observed: type, declared: config?.value_type, roundDigits: config?.round_digits,
      signalId: config?.mode === 'mapping' ? config.ref?.signal_id : undefined,
      computed: config?.mode === 'calculated', wideInteger, typeIssue,
    };
  });
}
