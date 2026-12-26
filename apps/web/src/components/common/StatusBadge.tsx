import React from 'react';

interface StatusBadgeProps {
  status: string;
  label?: string;
  className?: string;
}

export const StatusBadge: React.FC<StatusBadgeProps> = ({ status, label, className = '' }) => {
  const norm = (status || '').toUpperCase();

  let dotColor = '#94A3B8';
  let bgClasses = 'bg-slate-100 text-slate-700 border-slate-200';
  let defaultLabel = norm.replace(/_/g, ' ');

  if (norm === 'GOOD' || norm === 'ONLINE' || norm === 'HEALTHY' || norm === 'ACTIVE' || norm === 'PUBLISHED') {
    dotColor = '#0DBA67';
    bgClasses = 'bg-emerald-50 text-emerald-800 border-emerald-200';
    if (!label) defaultLabel = norm === 'GOOD' ? 'Good' : norm === 'ONLINE' ? 'Online' : norm === 'ACTIVE' ? 'Active' : 'Published';
  } else if (norm === 'UNCERTAIN' || norm === 'DEGRADED' || norm === 'WARN' || norm === 'WARNING' || norm === 'STALE' || norm === 'PARTIAL' || norm === 'DELAYED') {
    dotColor = '#F59E0B';
    bgClasses = 'bg-amber-50 text-amber-800 border-amber-200';
    if (!label) defaultLabel = norm.charAt(0) + norm.slice(1).toLowerCase();
  } else if (norm === 'BAD' || norm === 'OFFLINE' || norm === 'ERROR' || norm === 'FAILED' || norm === 'CRITICAL') {
    dotColor = '#EF4444';
    bgClasses = 'bg-red-50 text-red-800 border-red-200';
    if (!label) defaultLabel = norm === 'BAD' ? 'Bad' : norm === 'OFFLINE' ? 'Offline' : 'Error';
  } else if (norm === 'RUNNING' || norm === 'PROCESSING' || norm === 'GENERATING' || norm === 'QUEUED') {
    dotColor = '#2563EB';
    bgClasses = 'bg-blue-50 text-blue-800 border-blue-200';
    if (!label) defaultLabel = norm.charAt(0) + norm.slice(1).toLowerCase();
  } else if (norm === 'READ_ONLY' || norm === 'MIRRORED') {
    dotColor = '#7C3AED';
    bgClasses = 'bg-violet-50 text-violet-800 border-violet-200';
  } else if (norm === 'PAUSED') {
    dotColor = '#64748B';
    bgClasses = 'bg-slate-100 text-slate-700 border-slate-200';
    if (!label) defaultLabel = 'Paused';
  } else if (norm === 'NO_CONNECTION' || norm === 'UNKNOWN') {
    dotColor = '#CBD5E1';
    bgClasses = 'bg-slate-50 text-slate-600 border-slate-200';
    if (!label) defaultLabel = norm === 'NO_CONNECTION' ? 'Unknown (no connection to appliance)' : 'Unknown';
  } else if (norm === 'DISABLED') {
    dotColor = '#94A3B8';
    bgClasses = 'bg-slate-100 text-slate-500 border-slate-200';
    if (!label) defaultLabel = 'Disabled';
  } else if (norm === 'NO_DATA') {
    dotColor = '#94A3B8';
    bgClasses = 'bg-slate-50 text-slate-500 border-slate-200';
    if (!label) defaultLabel = 'No data';
  } else if (norm === 'DRAFT') {
    dotColor = '#64748B';
    bgClasses = 'bg-slate-100 text-slate-700 border-slate-200';
    if (!label) defaultLabel = 'Draft';
  }

  const text = label || defaultLabel;

  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[12px] font-semibold border ${bgClasses} ${className}`}
    >
      <span className="w-1.5 h-1.5 rounded-full flex-shrink-0" style={{ backgroundColor: dotColor }} />
      <span>{text}</span>
    </span>
  );
};
