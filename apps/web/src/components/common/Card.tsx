import React from 'react';

interface CardProps {
  title?: React.ReactNode;
  subtitle?: React.ReactNode;
  action?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  headerClassName?: string;
}

export const Card: React.FC<CardProps> = ({
  title,
  subtitle,
  action,
  children,
  className = '',
  headerClassName = '',
}) => {
  const hasHeader = Boolean(title || action);
  const isP0 = className.includes('p-0');

  return (
    <div className={`fx-card overflow-hidden ${className}`}>
      {hasHeader && (
        <div
          className={`px-3 py-3 md:px-5 md:py-3.5 border-b border-[#E3EAF3] flex flex-wrap items-center justify-between gap-2 ${headerClassName}`}
        >
          <div className="min-w-0 break-words">
            {typeof title === 'string' ? (
              <h3 className="text-[14px] font-bold text-[#111B37] tracking-tight">{title}</h3>
            ) : (
              title
            )}
            {subtitle && <p className="text-[12px] text-fx-muted mt-0.5">{subtitle}</p>}
          </div>
          {action && <div className="flex flex-wrap items-center gap-2">{action}</div>}
        </div>
      )}
      {isP0 ? children : <div className="min-w-0 p-3 md:p-5">{children}</div>}
    </div>
  );
};
