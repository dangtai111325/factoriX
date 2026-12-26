import React from 'react';

interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'outline' | 'danger' | 'ghost' | 'icon';
  size?: 'sm' | 'md' | 'lg';
  icon?: React.ReactNode;
  loading?: boolean;
}

/** Let navigation links share button geometry and tokens without nesting interactive controls. */
export function buttonClassName(variant: ButtonProps['variant'] = 'primary', size: ButtonProps['size'] = 'md') {
  const baseClasses =
    'inline-flex items-center justify-center font-semibold rounded-control transition-all duration-150 select-none cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed';

  const sizeClasses = {
    sm: 'h-8 px-2.5 text-[12px] gap-1.5',
    md: 'h-9 px-4 text-[13px] gap-2',
    lg: 'h-10 px-5 text-[14px] gap-2.5',
  };

  const variantClasses = {
    // Disabled primary buttons turn neutral gray: a faded red still reads as clickable (R2-DM-03).
    primary:
      'bg-[#D9141D] text-white hover:bg-[#C7111A] active:bg-[#A80F16] border border-[#D9141D] shadow-sm disabled:opacity-100 disabled:bg-[#E3EAF3] disabled:border-[#E3EAF3] disabled:text-[#94A3B8] disabled:shadow-none disabled:hover:bg-[#E3EAF3] disabled:active:bg-[#E3EAF3]',
    secondary:
      'bg-white text-[#334568] hover:bg-[#F9FAFD] hover:text-[#111B37] border border-[#D4DFEC]',
    outline:
      'bg-white text-[#334568] hover:bg-[#F9FAFD] hover:text-[#111B37] border border-[#D4DFEC] disabled:hover:bg-white disabled:hover:text-[#334568]',
    danger:
      'bg-white text-fx-primary hover:bg-[#FFF0F1] border border-[#FAC6C9] disabled:hover:bg-white',
    ghost:
      'bg-transparent text-fx-muted hover:bg-[#F1F5FA] hover:text-[#111B37]',
    icon:
      'h-9 w-9 p-0 bg-white text-[#334568] hover:bg-[#F9FAFD] hover:text-[#111B37] border border-[#D4DFEC]',
  };
  return [baseClasses, sizeClasses[size], variantClasses[variant]].join(' ');
}

export const Button: React.FC<ButtonProps> = ({
  children,
  variant = 'primary',
  size = 'md',
  icon,
  loading = false,
  className = '',
  disabled,
  ...props
}) => {
  return (
    <button
      className={`${buttonClassName(variant, size)} ${className}`}
      disabled={disabled || loading}
      {...props}
    >
      {loading ? (
        <span className="w-4 h-4 border-2 border-current border-t-transparent rounded-full animate-spin" />
      ) : (
        icon && <span className="flex-shrink-0">{icon}</span>
      )}
      {children}
    </button>
  );
};

export function IconButton({ label, children, ...props }: Omit<ButtonProps, 'icon' | 'variant'> & { label: string }) {
  return <Button {...props} type={props.type || 'button'} variant="icon" aria-label={label} title={props.title || label}>{children}</Button>;
}
