import type { ReactNode } from "react";

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon: ReactNode;
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-hairline bg-surface px-6 py-12 text-center">
      <div className="mb-3 text-ink-muted" aria-hidden="true">
        {icon}
      </div>
      <h3 className="text-sm font-medium text-ink">{title}</h3>
      <p className="mt-1 max-w-md text-xs leading-relaxed text-ink-secondary">{description}</p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}
