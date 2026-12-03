import type { HTMLAttributes, ReactNode } from "react";

interface CardProps extends Omit<HTMLAttributes<HTMLElement>, "title"> {
  title?: ReactNode;
  /** Right-aligned controls in the title row (buttons, selects). */
  actions?: ReactNode;
}

export default function Card({ title, actions, className, children, ...rest }: CardProps) {
  return (
    <section className={className ? `card ${className}` : "card"} {...rest}>
      {(title !== undefined || actions !== undefined) && (
        <div className="row card-head">
          {title !== undefined && <h2>{title}</h2>}
          {actions !== undefined && <div className="card-actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}
