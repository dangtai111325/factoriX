import type { ReactNode } from 'react';
import { AlertCircle, CheckCircle2, Info, TriangleAlert } from 'lucide-react';

const tones = {
  error: { icon: AlertCircle, style: 'border-[#FAC6C9] bg-[#FFF0F1] text-[#A61119]' },
  warning: { icon: TriangleAlert, style: 'border-[#FFE2A8] bg-[#FFF6E5] text-[#875000]' },
  success: { icon: CheckCircle2, style: 'border-[#A7E8CF] bg-[#EDFCF5] text-[#047451]' },
  info: { icon: Info, style: 'border-[#C9DCF5] bg-[#F1F7FF] text-[#25578B]' },
};

export function InlineNotice({ tone = 'error', children, className = '' }: {
  tone?: keyof typeof tones;
  children: ReactNode;
  className?: string;
}) {
  const { icon: Icon, style } = tones[tone];
  return <div role={tone === 'error' || tone === 'warning' ? 'alert' : 'status'}
    className={`flex min-w-0 items-start gap-2 rounded-control border px-3 py-2 text-xs leading-5 ${style} ${className}`}>
    <Icon size={15} aria-hidden="true" className="mt-0.5 shrink-0" />
    <div className="min-w-0 [overflow-wrap:anywhere]">{children}</div>
  </div>;
}
