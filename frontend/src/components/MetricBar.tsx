export type MetricBarTone = "healthy" | "warning" | "critical" | "accent";

const BAR_COLOR: Record<MetricBarTone, string> = {
  healthy: "bg-[var(--status-healthy)]",
  warning: "bg-[var(--status-warning)]",
  critical: "bg-[var(--status-critical)]",
  accent: "bg-accent",
};

export function resolveThresholdTone(
  percent: number | null | undefined,
  warningAt = 85,
  criticalAt = 95,
  baseTone: MetricBarTone = "healthy",
): MetricBarTone {
  if (percent === null || percent === undefined || !Number.isFinite(percent)) {
    return baseTone;
  }
  if (percent >= criticalAt) return "critical";
  if (percent >= warningAt) return "warning";
  return baseTone;
}

export function MetricBar({
  value,
  max = 100,
  tone,
  warningAt = 85,
  criticalAt = 95,
  label,
  testId,
}: {
  value: number | null | undefined;
  max?: number;
  tone?: MetricBarTone;
  warningAt?: number;
  criticalAt?: number;
  label?: string;
  testId?: string;
}) {
  const safeMax = Number.isFinite(max) && max > 0 ? max : 100;
  const hasNumericValue =
    value !== null && value !== undefined && Number.isFinite(value);
  const numericValue = hasNumericValue ? value : 0;
  const clampedValue = Math.max(0, Math.min(safeMax, numericValue));
  const rawPercent = (numericValue / safeMax) * 100;
  const clampedPercent = Math.max(0, Math.min(100, rawPercent));
  const ariaValueNow = hasNumericValue
    ? Math.max(0, Math.min(safeMax, Math.round(clampedValue * 10) / 10))
    : undefined;
  const resolvedTone: MetricBarTone =
    tone ?? resolveThresholdTone(rawPercent, warningAt, criticalAt);

  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={safeMax}
      aria-valuenow={ariaValueNow}
      className="h-1 w-full overflow-hidden rounded-full bg-hairline"
    >
      <div
        data-testid={testId}
        data-tone={resolvedTone}
        className={`h-full transition-[width] duration-150 ${BAR_COLOR[resolvedTone]}`}
        style={{ width: `${clampedPercent}%` }}
      />
    </div>
  );
}
