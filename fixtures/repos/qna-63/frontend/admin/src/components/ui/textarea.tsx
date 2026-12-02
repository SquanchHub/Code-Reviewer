import { cn } from '../../lib/utils';
import { fieldClass } from './field';

type TextareaProps = React.TextareaHTMLAttributes<HTMLTextAreaElement>;

export function Textarea({ className, ...props }: TextareaProps) {
  return (
    <textarea
      className={cn(fieldClass, className)}
      {...props}
    />
  );
}
