import { AlertTriangle } from "lucide-react";
import { HubProblemError } from "../api/client";

export function ProblemAlert({
  error,
  fallback = "An unexpected error occurred.",
}: {
  error: unknown;
  fallback?: string;
}) {
  if (!error) return null;
  const isProblem = error instanceof HubProblemError;
  const title = isProblem ? `${error.title} (${error.code})` : "Error";
  const detail = isProblem ? error.detail : error instanceof Error ? error.message : fallback;
  const fieldErrors = isProblem ? error.errors : [];
  const requestId = isProblem ? error.requestId : null;

  return (
    <div
      role="alert"
      className="rounded-lg border border-rose-500/40 bg-rose-950/40 p-3.5 text-sm text-rose-100"
    >
      <div className="flex items-start gap-2.5">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="font-medium text-rose-200">{title}</div>
          <p className="text-rose-100/90">{detail}</p>
          {fieldErrors.length > 0 && (
            <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-rose-200/90">
              {fieldErrors.map((err, idx) => (
                <li key={`${err.field}-${idx}`}>
                  <span className="font-mono">{err.field}</span>: {err.issue}
                </li>
              ))}
            </ul>
          )}
          {requestId && (
            <div className="pt-1 font-mono text-[11px] text-rose-300/80">
              Request ID: {requestId}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
