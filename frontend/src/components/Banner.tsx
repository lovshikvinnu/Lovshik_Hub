import type { ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

export type BannerTone = "info" | "healthy" | "warning" | "critical";

const TONE_BORDER: Record<BannerTone, string> = {
  info: "border-l-[var(--status-info)]",
  healthy: "border-l-[var(--status-healthy)]",
  warning: "border-l-[var(--status-warning)]",
  critical: "border-l-[var(--status-critical)]",
};

const TONE_ICON_COLOR: Record<BannerTone, string> = {
  info: "text-[var(--status-info)]",
  healthy: "text-[var(--status-healthy)]",
  warning: "text-[var(--status-warning)]",
  critical: "text-[var(--status-critical)]",
};

const TONE_TITLE_COLOR: Record<BannerTone, string> = {
  info: "text-[var(--status-info-text)]",
  healthy: "text-[var(--status-healthy-text)]",
  warning: "text-[var(--status-warning-text)]",
  critical: "text-[var(--status-critical-text)]",
};

const TONE_ICON = {
  info: Info,
  healthy: CheckCircle2,
  warning: AlertTriangle,
  critical: XCircle,
};

export function Banner({
  tone = "info",
  title,
  children,
  action,
  onDismiss,
  role,
}: {
  tone?: BannerTone;
  title?: string;
  children: ReactNode;
  action?: ReactNode;
  onDismiss?: () => void;
  role?: "alert" | "status";
}) {
  const Icon = TONE_ICON[tone];
  const resolvedRole = role ?? (tone === "critical" || tone === "warning" ? "alert" : "status");

  return (
    <div
      role={resolvedRole}
      className={`flex items-start justify-between gap-3 rounded-md border border-hairline border-l-2 bg-subtle px-3.5 py-2.5 text-xs text-ink ${TONE_BORDER[tone]}`}
    >
      <div className="flex min-w-0 flex-1 items-start gap-2.5">
        <Icon
          className={`mt-0.5 h-3.5 w-3.5 shrink-0 ${TONE_ICON_COLOR[tone]}`}
          strokeWidth={1.75}
          aria-hidden="true"
        />
        <div className="min-w-0 flex-1 space-y-0.5">
          {title && (
            <div className={`font-medium ${TONE_TITLE_COLOR[tone]}`}>{title}</div>
          )}
          <div className="leading-relaxed text-ink-secondary">{children}</div>
        </div>
      </div>

      {(action || onDismiss) && (
        <div className="flex shrink-0 items-center gap-2">
          {action}
          {onDismiss && (
            <button
              type="button"
              onClick={onDismiss}
              aria-label="Dismiss"
              className="rounded p-0.5 text-ink-muted transition-colors duration-150 hover:bg-elevated hover:text-ink"
            >
              <X className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />
            </button>
          )}
        </div>
      )}
    </div>
  );
}
