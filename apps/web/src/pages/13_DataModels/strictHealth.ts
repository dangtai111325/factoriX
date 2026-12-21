import { nodeAt } from './json';
import type { JNode } from '../06_AddDataWizard/jsonTree';

const reasons: Record<string, string> = {
  TIME_SKEW: 'Input timestamps differ by more than 2 seconds',
  AGE_EXCEEDED: 'An input is older than 5 seconds',
  QUALITY_NOT_GOOD: 'An input has insufficient quality',
  MISSING: 'An input is unavailable',
  UNAUTHORIZED: 'Input access denied. Check Edge sharing and Center policy',
  INACTIVE: 'An input is inactive',
  UNIT_MISMATCH: 'Input units do not match the model',
  INVALID_VALUE: 'An input is not a valid number',
  CLOCK_MISSING: 'An input timestamp is missing',
  CLOCK_INCOMPARABLE: 'Input timestamps use incompatible clocks',
  CLOCK_FUTURE: 'An input timestamp is in the future',
  INVALID_DENOMINATOR: 'The combined flow rate must be positive',
};

export function strictHealth(body: JNode | null, now: number) {
  const read = (key: string) => {
    const node = nodeAt(body, [key]);
    return node?.kind === 'string' ? node.value : '';
  };
  const evaluated = Date.parse(read('evaluated_at'));
  if (!Number.isFinite(evaluated)) return { valid: false, text: 'Waiting for evaluation' };
  if (now - evaluated > 5000) return { valid: false, text: 'Last evaluation is stale' };
  const valid = read('status') === 'VALID' && read('coverage') === '2/2';
  const reason = read('reason');
  const summary = valid ? 'Valid' : reasons[reason] || reason || 'Incomplete';
  return { valid, text: [summary, read('coverage')].filter(Boolean).join(' · ') };
}
