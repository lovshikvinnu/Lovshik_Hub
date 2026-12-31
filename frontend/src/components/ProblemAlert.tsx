import { AlertTriangle } from "lucide-react";
import { HubProblemError } from "../api/client";

export function ProblemAlert({
  error,
  fallback = "An unexpected error occurred.",
  hideFieldErrors = false,
}: {
  error: unknown;
  fallback?: string;
  hideFieldErrors?: boolean;
}) {
  if (!error) return null;
  const isProblem = error instanceof HubProblemError;
  const title = isProblem ? `${error.title} (${error.code})` : "Error";
  const detail = isProblem ? error.detail : error instanceof Error ? error.message : fallback;
  const fieldErrors = isProblem && !hideFieldErrors ? error.errors : [];
  const requestId = isProblem ? error.requestId : null;

  return (
    <div
      role="alert"
      className="rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-subtle px-3.5 py-3 text-xs text-ink"
    >
      <div className="flex items-start gap-2.5">
        <AlertTriangle
          className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-critical)]"
          strokeWidth={1.75}
          aria-hidden="true"
        />
        <div className="min-w-0 flex-1 space-y-1">
          <div className="font-mono text-[11px] font-medium text-[var(--status-critical-text)] tabular-nums">
            {title}
          </div>
          <p className="text-xs leading-relaxed text-ink-secondary">{detail}</p>
          {fieldErrors.length > 0 && (
            <ul className="mt-1.5 space-y-1 border-t border-hairline pt-2 text-[11px] text-ink-secondary">
              {fieldErrors.map((err, idx) => (
                <li key={`${err.field}-${idx}`} className="flex gap-1.5">
                  <span className="text-ink-muted" aria-hidden="true">
                    ·
                  </span>
                  <span>
                    <span className="font-mono text-ink">{err.field}</span>: {err.issue}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {requestId && (
            <div className="pt-1 font-mono text-[11px] text-ink-muted tabular-nums">
              Request ID: {requestId}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
