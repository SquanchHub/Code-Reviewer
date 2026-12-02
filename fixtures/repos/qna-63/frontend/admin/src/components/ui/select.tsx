import { cn } from '../../lib/utils';
import { fieldClass } from './field';

type SelectProps = React.SelectHTMLAttributes<HTMLSelectElement>;

export function Select({ className, ...props }: SelectProps) {
  return <select className={cn(fieldClass, 'w-auto', className)} {...props} />;
}
