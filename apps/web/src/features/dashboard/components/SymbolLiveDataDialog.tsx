/**
 * All configured data sources of one canvas symbol/image, opened from the object in view mode.
 * Values come from the dashboard runtime store, so the table updates with the same push/poll path as
 * every widget; nothing here computes a status of its own.
 */
import React from 'react';
import { Dialog } from '../../../pages/13_DataModels/ui';
import { formatValue, STATE_LABEL, stateColor } from '../format';
import { useCanvasObjectData } from '../runtime/RuntimeProvider';
import type { CanvasObject, SeriesData, ThemeTokens } from '../types';

const sourceKind = (s: SeriesData): string => {
  const kind = s.binding.source?.kind;
  if (kind === 'model_field') return 'Data model';
  if (kind === 'signal_key') return 'Signal key';
  return 'Signal';
};

const valueText = (s: SeriesData, theme: ThemeTokens): { text: string; color: string } => {
  if (s.error) return { text: s.error.message, color: theme.bad };
  if (!s.latest) return { text: '—', color: theme.text_muted };
  const state = s.latest.state;
  return {
    text: formatValue(s.latest.value, { unit: s.unit, showUnit: true, decimals: 2, nullText: '—' }),
    color: state === 'good' ? theme.text : stateColor(state, theme),
  };
};

export const SymbolLiveDataDialog: React.FC<{
  object: CanvasObject | null;
  theme: ThemeTokens;
  onClose: () => void;
}> = ({ object, theme, onClose }) => {
  if (!object) return null;
  return <LiveDataBody object={object} theme={theme} onClose={onClose} />;
};

const LiveDataBody: React.FC<{ object: CanvasObject; theme: ThemeTokens; onClose: () => void }> = ({ object, theme, onClose }) => {
  const series = useCanvasObjectData(object);
  return (
    <Dialog open title={object.label || 'Live data'} subtitle={`${series.length} data source${series.length === 1 ? '' : 's'}`} onClose={onClose} width="md">
      {series.length === 0 ? (
        <p className="text-[13px]" style={{ color: theme.text_muted }}>
          No data source is configured for this object yet. Add one in Studio under “Live data”.
        </p>
      ) : (
        <table className="w-full text-[13px]" style={{ borderCollapse: 'collapse' }}>
          <thead>
            <tr style={{ color: theme.text_muted, textAlign: 'left' }}>
              <th className="py-1 pr-3 font-medium">Point</th>
              <th className="py-1 pr-3 font-medium">Source</th>
              <th className="py-1 pr-3 font-medium text-right">Value</th>
              <th className="py-1 font-medium">Quality</th>
            </tr>
          </thead>
          <tbody>
            {series.map((s) => {
              const value = valueText(s, theme);
              const state = s.latest?.state;
              return (
                <tr key={s.binding.id} style={{ borderTop: `1px solid ${theme.border}` }}>
                  <td className="py-1.5 pr-3">
                    <span style={{ color: theme.text, fontWeight: 600 }}>{s.label}</span>
                    {s.role ? <span style={{ color: theme.text_muted }}> · {s.role}</span> : null}
                  </td>
                  <td className="py-1.5 pr-3" style={{ color: theme.text_muted }}>
                    {sourceKind(s)}
                  </td>
                  <td className="py-1.5 pr-3 text-right" style={{ color: value.color, fontVariantNumeric: 'tabular-nums', fontWeight: 600 }}>
                    {value.text}
                  </td>
                  <td className="py-1.5" style={{ color: state && state !== 'good' ? stateColor(state, theme) : theme.text_muted }}>
                    {state && state !== 'unknown' ? STATE_LABEL[state] : 'Unknown'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </Dialog>
  );
};
