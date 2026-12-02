import { cn } from '../../lib/utils';
import { fieldClass } from './field';

type InputProps = React.InputHTMLAttributes<HTMLInputElement>;

export function Input({ className, ...props }: InputProps) {
  return (
    <input
      className={cn(fieldClass, className)}
      {...props}
    />
  );
}
