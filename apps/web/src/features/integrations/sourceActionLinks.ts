import { curlExample, modelLatestExample } from './explorerExamples';
import type { Source } from '../dataSources/api';

export function canonicalId(value: string): boolean {
  return /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(value);
}

export function sourceApiExample(pointId: string, origin: string): string {
  if (!canonicalId(pointId)) throw new Error('Invalid point ID.');
  return curlExample({ method: 'GET', path: '/points/' + pointId + '/latest' }, origin);
}

export function modelApiExample(modelId: string, origin: string): string {
  return modelLatestExample(modelId, origin);
}

export function outputSourceLink(source: Pick<Source, 'point_id' | 'kind' | 'capabilities'>): string | null {
  if (!canonicalId(source.point_id) || !['signal', 'model_field'].includes(source.kind) || !source.capabilities.latest) return null;
  return '/integrations/outputs?' + new URLSearchParams({ kind: source.kind, pointId: source.point_id }).toString();
}
