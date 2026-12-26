import { useEffect, useState } from 'react';
import { api, ApiError } from '../../api/client';
import { useAuth } from '../auth';
import type { GenerateInput, Page, ReportInfo, ReportPreview, ReportRun, ReportSchedule, ReportSource, ReportTemplate, ScheduleDraft, SchedulePreview, Shift, ShiftDraft, ShiftPreview, TemplateDraft } from './reportTypes';

const base = '/api/v1/reports';
export function reportGet<T>(path: string, signal?: AbortSignal) {
  return api<T>(base + path, { signal, cache: 'no-store' });
}
export function reportWrite<T>(path: string, body: object, method: 'POST' | 'PUT' = 'POST') {
  return api<T>(base + path, { method, cache: 'no-store', body: JSON.stringify(body) });
}
export function reportUrl(path: string, params: Record<string, string | null | undefined>) {
  const query = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => { if (value) query.set(key, value); });
  return path + (query.size ? '?' + query : '');
}
export function useReportAccess() {
  const { state } = useAuth();
  const identity = state.status === 'authenticated' ? state.user.admin_id : '';
  const [result, setResult] = useState<{ identity: string; info: ReportInfo | null } | null>(null);
  useEffect(() => {
    if (!identity) { setResult(null); return; }
    const controller = new AbortController();
    reportGet<ReportInfo>('/info', controller.signal).then(info => {
      if (!controller.signal.aborted) setResult({ identity, info });
    }).catch(() => { if (!controller.signal.aborted) setResult({ identity, info: null }); });
    return () => controller.abort();
  }, [identity]);
  return result?.identity === identity ? { info: result.info, loading: false } : { info: null, loading: !!identity };
}
export function reportError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 409) return 'The revision changed. Refresh and review before retrying.';
    if (error.status === 403) return 'Your account does not have permission for this action.';
    return error.message || 'The report request failed.';
  }
  return 'Could not confirm the request. Refresh before retrying.';
}
export type ReportPage<T> = Page<T>;
export type ReportSourcePage = Page<ReportSource>;
export const previewTemplate = (draft: TemplateDraft, range: GenerateInput['range']) =>
  reportWrite<ReportPreview>('/templates/preview', { template: draft, range });
export const saveTemplate = (draft: TemplateDraft, existing?: ReportTemplate) =>
  existing ? reportWrite<ReportTemplate>('/templates/' + encodeURIComponent(existing.id), { ...draft, expected_revision: existing.revision }, 'PUT') :
    reportWrite<ReportTemplate>('/templates', draft);
export const generateReport = (input: GenerateInput) => reportWrite<ReportRun>('/runs', input);
export const saveSchedule = (draft: ScheduleDraft, existing?: ReportSchedule) =>
  existing ? reportWrite<ReportSchedule>('/schedules/' + encodeURIComponent(existing.id), { ...draft, expected_revision: existing.revision }, 'PUT') :
    reportWrite<ReportSchedule>('/schedules', draft);
export const previewSchedule = (draft: ScheduleDraft) => reportWrite<SchedulePreview>('/schedules/preview', draft);
export const saveShift = (draft: ShiftDraft, existing?: Shift) =>
  existing ? reportWrite<Shift>('/shifts/' + encodeURIComponent(existing.id), { ...draft, expected_revision: existing.revision }, 'PUT') :
    reportWrite<Shift>('/shifts', draft);
export const previewShift = (draft: ShiftDraft, date: string) => reportWrite<ShiftPreview>('/shifts/preview', { shift: draft, date });
export async function downloadReport(id: string, format: 'pdf' | 'csv') {
  const response = await fetch(base + '/runs/' + encodeURIComponent(id) + '/' + format, { credentials: 'same-origin', cache: 'no-store' });
  if (!response.ok) throw new ApiError(response.status, 'The artifact could not be downloaded.');
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url; link.download = 'report-' + id + '.' + format; link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
