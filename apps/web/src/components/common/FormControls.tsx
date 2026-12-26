import React from 'react';

type ControlSize = 'compact' | 'default' | 'large';
const sizes: Record<ControlSize, string> = { compact: 'fx-control-compact', default: '', large: 'fx-control-large' };
type InputProps = React.InputHTMLAttributes<HTMLInputElement> & { controlSize?: ControlSize };
export function TextInput({ controlSize = 'default', className = '', ...props }: InputProps) {
  return <input {...props} className={['fx-input', sizes[controlSize], className].join(' ')} />;
}
export function NumberInput(props: Omit<InputProps, 'type'>) { return <TextInput {...props} type="number" />; }
export function DateTimePicker(props: Omit<InputProps, 'type'>) { return <TextInput {...props} type="datetime-local" />; }
export function SearchInput(props: Omit<InputProps, 'type'>) { return <TextInput {...props} type="search" />; }
export function Select({ controlSize = 'default', className = '', ...props }: React.SelectHTMLAttributes<HTMLSelectElement> & { controlSize?: ControlSize }) {
  return <select {...props} className={['fx-input', sizes[controlSize], className].join(' ')} />;
}
export function Checkbox(props: Omit<InputProps, 'type'>) { return <input {...props} type="checkbox" className={'fx-choice ' + (props.className || '')} />; }
export function Radio(props: Omit<InputProps, 'type'>) { return <input {...props} type="radio" className={'fx-choice ' + (props.className || '')} />; }
export function Switch(props: Omit<InputProps, 'type' | 'role'>) { return <input {...props} type="checkbox" role="switch" className={'fx-choice ' + (props.className || '')} />; }

export const TextArea = React.forwardRef<HTMLTextAreaElement, React.TextareaHTMLAttributes<HTMLTextAreaElement>>(
  function TextArea({ className = '', rows = 3, ...props }, ref) {
    return <textarea {...props} rows={rows} ref={ref} className={['fx-input !py-2', className].join(' ')} />;
  },
);
