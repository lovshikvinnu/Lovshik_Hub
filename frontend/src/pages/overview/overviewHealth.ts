import type {
  BackupRepoStatusResponse,
  BackupStatusSummaryResponse,
  SystemStatusResponse,
} from "../../api/types";
import { formatBytes, formatGiB, formatTimestamp, formatUptime } from "../../lib/format";

export type HealthTone = "healthy" | "warning" | "critical" | "unknown" | "neutral";
export type DataProvenance = "live" | "cached" | "fallback" | "unavailable" | "loading";

export interface ComponentDetailRow {
  label: string;
  value: string;
  mono?: boolean;
}

export interface InfrastructureComponent {
  id: "agent" | "docker" | "caddy" | "backup-repo" | "offsite-s3";
  name: string;
  role: string;
  critical: boolean;
  statusLabel: string;
  tone: HealthTone;
  summary: string;
  provenance: DataProvenance;
  provenanceLabel: string;
  linkTo: "/system" | "/backups";
  linkLabel: string;
  details: ComponentDetailRow[];
}

export interface OverallHealthSummary {
  label: "Operational" | "Attention" | "Degraded" | "Agent Offline" | "Unknown";
  tone: HealthTone;
  description: string;
}

export interface BackupFreshnessInfo {
  label: string;
  sub: string;
  state: "healthy" | "warning" | "critical" | "unknown";
}

const STALE_BACKUP_MS = 48 * 60 * 60 * 1000;

export function formatAgeShort(isoString: string | null | undefined, nowMs = Date.now()): string | null {
  if (!isoString) return null;
  const ts = new Date(isoString).getTime();
  if (Number.isNaN(ts)) return null;
  const diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours < 48) return `${diffHours}h ago`;
  return `${Math.floor(diffHours / 24)}d ago`;
}

export function getBackupFreshnessLabel(
  lastSucceededAt: string | null | undefined,
  failed24h: number,
  options?: {
    repoInitialized?: boolean;
    passwordCustodyOk?: boolean;
    agentReachable?: boolean;
    fromFallback?: boolean;
  },
): BackupFreshnessInfo {
  const fallbackSuffix = options?.fromFallback ? " · via system status" : "";
  if (failed24h > 0) {
    return {
      label: `${failed24h} failed`,
      sub: `in last 24h${fallbackSuffix}`,
      state: "critical",
    };
  }
  if (options?.repoInitialized === false) {
    return {
      label: "Uninitialized",
      sub: `local repo not initialized${fallbackSuffix}`,
      state: "critical",
    };
  }
  if (options?.passwordCustodyOk === false) {
    return {
      label: "Custody error",
      sub: `check 0600 key custody${fallbackSuffix}`,
      state: "critical",
    };
  }
  if (!lastSucceededAt) {
    return {
      label: "Never",
      sub: `no completed snapshots${fallbackSuffix}`,
      state: "warning",
    };
  }
  const ts = new Date(lastSucceededAt).getTime();
  if (Number.isNaN(ts)) {
    return {
      label: "Unknown",
      sub: `invalid timestamp${fallbackSuffix}`,
      state: "unknown",
    };
  }
  const ageMs = Date.now() - ts;
  const ageHours = Math.max(0, Math.floor(ageMs / (60 * 60 * 1000)));
  const rel =
    ageHours >= 24 ? `${Math.floor(ageHours / 24)}d ago` : ageHours === 0 ? "<1h ago" : `${ageHours}h ago`;
  if (ageMs > STALE_BACKUP_MS) {
    return {
      label: ageHours >= 48 ? `${Math.floor(ageHours / 24)}d ago` : `${ageHours}h ago`,
      sub: `stale (>48h)${fallbackSuffix}`,
      state: "warning",
    };
  }
  if (options?.agentReachable === false) {
    return {
      label: rel,
      sub: `last snapshot · agent offline${fallbackSuffix}`,
      state: "warning",
    };
  }
  if (options?.fromFallback) {
    return {
      label: rel,
      sub: "backups API failed · via system status",
      state: "warning",
    };
  }
  return {
    label: rel,
    sub: "within 48h window",
    state: "healthy",
  };
}

function getSysProvenance(
  status: SystemStatusResponse | undefined,
  isLoading: boolean,
  hasError: boolean,
): { provenance: DataProvenance; label: string } {
  if (!status && isLoading) return { provenance: "loading", label: "Loading" };
  if (!status) return { provenance: "unavailable", label: "Unavailable" };
  if (hasError) {
    const age = formatAgeShort(status.collected_at);
    return { provenance: "cached", label: age ? `Cached · ${age}` : "Cached" };
  }
  const age = formatAgeShort(status.collected_at);
  return { provenance: "live", label: age ? `Live · ${age}` : "Live" };
}

export function deriveInfrastructureComponents({
  status,
  statusLoading,
  statusError,
  backupsStatus,
  backupsLoading,
  backupsError,
  backupFallback,
  backupFreshness,
}: {
  status: SystemStatusResponse | undefined;
  statusLoading: boolean;
  statusError: boolean;
  backupsStatus: BackupRepoStatusResponse | undefined;
  backupsLoading: boolean;
  backupsError: boolean;
  backupFallback: BackupStatusSummaryResponse | null;
  backupFreshness: BackupFreshnessInfo | null;
}): InfrastructureComponent[] {
  const sysProv = getSysProvenance(status, statusLoading, statusError);

  const agentComponent: InfrastructureComponent = !status
    ? {
        id: "agent",
        name: "Execution Agent",
        role: "Privileged IPC daemon",
        critical: true,
        statusLabel: statusLoading ? "Checking" : "Unavailable",
        tone: statusLoading ? "neutral" : "unknown",
        summary: statusLoading ? "Querying system status…" : "System status endpoint unreachable.",
        provenance: sysProv.provenance,
        provenanceLabel: sysProv.label,
        linkTo: "/system",
        linkLabel: "Open System Status",
        details: [
          { label: "Data Source", value: "GET /api/v1/system/status", mono: true },
          { label: "State", value: statusLoading ? "loading" : "unavailable" },
        ],
      }
    : status.agent_reachable
      ? {
          id: "agent",
          name: "Execution Agent",
          role: "Privileged IPC daemon",
          critical: true,
          statusLabel: statusError ? "Cached OK" : "Healthy",
          tone: statusError ? "warning" : "healthy",
          summary: statusError
            ? "Last known reachable snapshot; latest poll failed."
            : "Responding over Unix domain socket.",
          provenance: sysProv.provenance,
          provenanceLabel: sysProv.label,
          linkTo: "/system",
          linkLabel: "Open System Status",
          details: [
            { label: "Overall API Status", value: status.status },
            { label: "Collected At", value: formatTimestamp(status.collected_at), mono: true },
            { label: "Host Uptime", value: formatUptime(status.host?.uptime_seconds ?? null), mono: true },
            { label: "Active Warnings", value: String(status.warnings.length), mono: true },
          ],
        }
      : {
          id: "agent",
          name: "Execution Agent",
          role: "Privileged IPC daemon",
          critical: true,
          statusLabel: "Offline",
          tone: "critical",
          summary: "Unreachable. Live host, Docker, and Caddy telemetry are unavailable.",
          provenance: sysProv.provenance,
          provenanceLabel: sysProv.label,
          linkTo: "/system",
          linkLabel: "Inspect System",
          details: [
            { label: "Reachable", value: "false", mono: true },
            { label: "API Status", value: status.status },
            { label: "Collected At", value: formatTimestamp(status.collected_at), mono: true },
          ],
        };

  const dockerComponent: InfrastructureComponent = !status
    ? {
        id: "docker",
        name: "Docker Engine",
        role: "Container runtime",
        critical: true,
        statusLabel: statusLoading ? "Checking" : "Unavailable",
        tone: statusLoading ? "neutral" : "unknown",
        summary: statusLoading ? "Querying runtime status…" : "No runtime telemetry available.",
        provenance: sysProv.provenance,
        provenanceLabel: sysProv.label,
        linkTo: "/system",
        linkLabel: "Open System Status",
        details: [{ label: "Data Source", value: "GET /api/v1/system/status", mono: true }],
      }
    : !status.agent_reachable
      ? {
          id: "docker",
          name: "Docker Engine",
          role: "Container runtime",
          critical: true,
          statusLabel: "Unknown",
          tone: "unknown",
          summary: "Cannot verify Docker while execution agent is offline.",
          provenance: "unavailable",
          provenanceLabel: "Agent offline",
          linkTo: "/system",
          linkLabel: "Open System Status",
          details: [
            { label: "Reachable", value: "unknown (agent offline)" },
            { label: "Last Snapshot", value: formatTimestamp(status.collected_at), mono: true },
          ],
        }
      : status.docker.reachable
        ? {
            id: "docker",
            name: "Docker Engine",
            role: "Container runtime",
            critical: true,
            statusLabel: statusError
              ? "Cached OK"
              : status.containers_summary.unhealthy > 0
                ? "Degraded"
                : "Healthy",
            tone:
              status.containers_summary.unhealthy > 0 || statusError ? "warning" : "healthy",
            summary:
              status.containers_summary.unhealthy > 0
                ? `${status.containers_summary.unhealthy} unhealthy container${status.containers_summary.unhealthy === 1 ? "" : "s"} reported.`
                : `${status.containers_summary.running} of ${status.containers_summary.total} containers running.`,
            provenance: sysProv.provenance,
            provenanceLabel: sysProv.label,
            linkTo: "/system",
            linkLabel: "Open System Status",
            details: [
              { label: "Version", value: status.docker.version ?? "—", mono: true },
              { label: "API Version", value: status.docker.api_version ?? "—", mono: true },
              { label: "Compose", value: status.docker.compose_version ?? (status.docker.compose_available ? "available" : "missing"), mono: true },
              { label: "cgroup", value: status.docker.cgroup_driver && status.docker.cgroup_version ? `${status.docker.cgroup_driver} (v${status.docker.cgroup_version})` : "—", mono: true },
              {
                label: "Containers",
                value: `${status.containers_summary.running} running · ${status.containers_summary.stopped} stopped · ${status.containers_summary.unhealthy} unhealthy`,
                mono: true,
              },
              {
                label: "Memory Budget",
                value: `${formatGiB(status.memory_budget.allocated_limits_mb * 1024 * 1024)} / ${formatGiB(status.memory_budget.allocatable_mb * 1024 * 1024)} GiB (${status.memory_budget.mode})`,
                mono: true,
              },
            ],
          }
        : {
            id: "docker",
            name: "Docker Engine",
            role: "Container runtime",
            critical: true,
            statusLabel: "Unreachable",
            tone: "critical",
            summary: "Docker daemon is not responding to the execution agent.",
            provenance: sysProv.provenance,
            provenanceLabel: sysProv.label,
            linkTo: "/system",
            linkLabel: "Inspect System",
            details: [
              { label: "Reachable", value: "false", mono: true },
              { label: "Collected At", value: formatTimestamp(status.collected_at), mono: true },
            ],
          };

  const caddyComponent: InfrastructureComponent = !status
    ? {
        id: "caddy",
        name: "Caddy Ingress",
        role: "Reverse proxy & TLS",
        critical: true,
        statusLabel: statusLoading ? "Checking" : "Unavailable",
        tone: statusLoading ? "neutral" : "unknown",
        summary: statusLoading ? "Querying ingress status…" : "No ingress telemetry available.",
        provenance: sysProv.provenance,
        provenanceLabel: sysProv.label,
        linkTo: "/system",
        linkLabel: "Open System Status",
        details: [{ label: "Data Source", value: "GET /api/v1/system/status", mono: true }],
      }
    : !status.agent_reachable
      ? {
          id: "caddy",
          name: "Caddy Ingress",
          role: "Reverse proxy & TLS",
          critical: true,
          statusLabel: "Unknown",
          tone: "unknown",
          summary: "Cannot verify Caddy while execution agent is offline.",
          provenance: "unavailable",
          provenanceLabel: "Agent offline",
          linkTo: "/system",
          linkLabel: "Open System Status",
          details: [
            { label: "Reachable", value: "unknown (agent offline)" },
            { label: "Last Snapshot", value: formatTimestamp(status.collected_at), mono: true },
          ],
        }
      : status.caddy.reachable
        ? {
            id: "caddy",
            name: "Caddy Ingress",
            role: "Reverse proxy & TLS",
            critical: true,
            statusLabel: statusError ? "Cached OK" : "Healthy",
            tone: statusError ? "warning" : "healthy",
            summary: statusError
              ? "Last known reachable snapshot; latest poll failed."
              : "Admin socket reachable and serving ingress config.",
            provenance: sysProv.provenance,
            provenanceLabel: sysProv.label,
            linkTo: "/system",
            linkLabel: "Open System Status",
            details: [
              { label: "Status", value: status.caddy.status ?? "—" },
              { label: "Uptime", value: formatUptime(status.caddy.uptime_seconds), mono: true },
              { label: "Collected At", value: formatTimestamp(status.collected_at), mono: true },
            ],
          }
        : {
            id: "caddy",
            name: "Caddy Ingress",
            role: "Reverse proxy & TLS",
            critical: true,
            statusLabel: "Unreachable",
            tone: "critical",
            summary: "Caddy admin socket is not reachable.",
            provenance: sysProv.provenance,
            provenanceLabel: sysProv.label,
            linkTo: "/system",
            linkLabel: "Inspect System",
            details: [
              { label: "Reachable", value: "false", mono: true },
              { label: "Status", value: status.caddy.status ?? "—" },
              { label: "Collected At", value: formatTimestamp(status.collected_at), mono: true },
            ],
          };

  const usingFallback = Boolean(!backupsStatus && backupsError && backupFallback);
  const backupsStillLoading = Boolean(!backupsStatus && backupsLoading);
  const backupProv: DataProvenance = backupsStillLoading
    ? "loading"
    : !backupsStatus && !backupFallback
      ? "unavailable"
      : usingFallback
        ? "fallback"
        : backupsError
          ? "cached"
          : "live";
  const backupProvLabel =
    backupProv === "loading"
      ? "Loading"
      : backupProv === "unavailable"
        ? "Unavailable"
        : backupProv === "fallback"
          ? "Fallback · system status"
          : backupProv === "cached"
            ? "Cached"
            : "Live";

  const backupRepoComponent: InfrastructureComponent = backupsStillLoading
    ? {
        id: "backup-repo",
        name: "Backup Repository",
        role: "Local Restic primary",
        critical: true,
        statusLabel: "Checking",
        tone: "unknown",
        summary: backupFallback
          ? "Waiting for repository status (system summary loaded; init/custody unverified)."
          : "Checking repository status…",
        provenance: "loading",
        provenanceLabel: "Loading",
        linkTo: "/backups",
        linkLabel: "Open Backups",
        details: [
          { label: "Data Source", value: "GET /api/v1/backups/status", mono: true },
          ...(backupFallback
            ? [
                { label: "System Summary Last Succeeded", value: formatTimestamp(backupFallback.last_succeeded_at), mono: true },
                { label: "System Summary Failed (24h)", value: String(backupFallback.failed_24h), mono: true },
              ]
            : []),
        ],
      }
    : !backupsStatus && !backupFallback
      ? {
          id: "backup-repo",
          name: "Backup Repository",
          role: "Local Restic primary",
          critical: true,
          statusLabel: "Unavailable",
          tone: "unknown",
          summary: "Backup status endpoint unreachable.",
          provenance: backupProv,
          provenanceLabel: backupProvLabel,
          linkTo: "/backups",
          linkLabel: "Open Backups",
          details: [{ label: "Data Source", value: "GET /api/v1/backups/status", mono: true }],
        }
      : (() => {
          const effectiveTone: HealthTone = backupFreshness
            ? backupFreshness.state
            : "unknown";
          const resticMissing = Boolean(backupsStatus && !backupsStatus.restic_available);
          const uninitialized = Boolean(backupsStatus && !backupsStatus.repo_initialized);
          const custodyError = Boolean(backupsStatus && !backupsStatus.password_custody_ok);
          const backupAgentOffline = Boolean(backupsStatus && !backupsStatus.agent_reachable);
          const lowDisk = Boolean(backupsStatus && !backupsStatus.free_bytes_ok);
          const backupIsCached = Boolean(backupsStatus && backupsError);

          let finalTone: HealthTone;
          if (effectiveTone === "critical" || custodyError || uninitialized || resticMissing) {
            finalTone = "critical";
          } else if (effectiveTone === "unknown" || backupAgentOffline) {
            finalTone = "unknown";
          } else if (effectiveTone === "warning" || lowDisk || backupIsCached || usingFallback) {
            finalTone = "warning";
          } else {
            finalTone = "healthy";
          }

          const statusLabel =
            finalTone === "critical"
              ? custodyError
                ? "Custody Error"
                : resticMissing
                  ? "Restic Missing"
                  : uninitialized
                    ? "Uninitialized"
                    : "Degraded"
              : finalTone === "unknown"
                ? backupAgentOffline
                  ? "Agent Offline"
                  : "Unknown"
                : finalTone === "warning"
                  ? usingFallback
                    ? "Fallback"
                    : backupIsCached
                      ? "Cached"
                      : lowDisk
                        ? "Low Disk"
                        : "Attention"
                  : "Healthy";
          const summary = backupIsCached
            ? `Cached snapshot (latest poll failed) · ${backupFreshness ? backupFreshness.label : "status loaded"}`
            : resticMissing
              ? "restic binary is unavailable on the execution agent."
              : backupAgentOffline
                ? "Execution agent unreachable for repository verification."
                : backupFreshness
                  ? `${backupFreshness.label} · ${backupFreshness.sub}`
                  : "Repository status loaded.";
          const details: ComponentDetailRow[] = [];
          if (backupsStatus) {
            details.push(
              { label: "Backend", value: backupsStatus.backend, mono: true },
              { label: "Restic Version", value: backupsStatus.restic_version ?? (backupsStatus.restic_available ? "available" : "missing"), mono: true },
              { label: "Agent Reachable", value: backupsStatus.agent_reachable ? "true" : "false", mono: true },
              { label: "Initialized", value: backupsStatus.repo_initialized ? "yes" : "no" },
              { label: "Key Custody (0600)", value: backupsStatus.password_custody_ok ? "ok" : (backupsStatus.password_custody_error ?? "error") },
              { label: "Free Space", value: formatBytes(backupsStatus.free_bytes), mono: true },
              { label: "Scheduler", value: backupsStatus.scheduler_enabled ? "enabled" : "disabled" },
              { label: "Last Succeeded", value: formatTimestamp(backupsStatus.last_succeeded_at), mono: true },
              { label: "Last Verified", value: formatTimestamp(backupsStatus.last_verified_at), mono: true },
              { label: "Failed (24h)", value: String(backupsStatus.failed_24h), mono: true },
            );
          } else if (backupFallback) {
            details.push(
              { label: "Source", value: "system.status.backups (fallback)" },
              { label: "Last Succeeded", value: formatTimestamp(backupFallback.last_succeeded_at), mono: true },
              { label: "Total Succeeded", value: String(backupFallback.total_succeeded), mono: true },
              { label: "Failed (24h)", value: String(backupFallback.failed_24h), mono: true },
              { label: "Scheduler", value: backupFallback.scheduler_enabled ? "enabled" : "disabled" },
            );
          }
          return {
            id: "backup-repo",
            name: "Backup Repository",
            role: "Local Restic primary",
            critical: true,
            statusLabel,
            tone: finalTone,
            summary,
            provenance: backupProv,
            provenanceLabel: backupProvLabel,
            linkTo: "/backups",
            linkLabel: "Open Backups",
            details,
          };
        })();

  const components: InfrastructureComponent[] = [
    agentComponent,
    dockerComponent,
    caddyComponent,
    backupRepoComponent,
  ];

  // Include Offsite S3 only when repository status reports offsite metadata so it is never fabricated.
  if (backupsStatus?.offsite) {
    const off = backupsStatus.offsite;
    const tone: HealthTone = !off.enabled
      ? "neutral"
      : !off.credentials_custody_ok || off.last_sync_ok === false
        ? "critical"
        : !off.repo_initialized || off.last_check_errors_found
          ? "warning"
          : off.last_sync_ok === true
            ? "healthy"
            : "unknown";
    const statusLabel = !off.enabled
      ? "Not Configured"
      : !off.credentials_custody_ok
        ? "Custody Error"
        : !off.repo_initialized
          ? "Uninitialized"
          : off.last_sync_ok === false
            ? "Sync Failed"
            : off.last_check_errors_found
              ? "Check Warning"
              : off.last_sync_ok === true
                ? "Synced"
                : "Pending Sync";
    components.push({
      id: "offsite-s3",
      name: "Offsite S3",
      role: "Offsite Restic replication",
      critical: false,
      statusLabel,
      tone,
      summary: !off.enabled
        ? "Offsite replication is not enabled."
        : off.last_sync_at
          ? `Last sync ${formatAgeShort(off.last_sync_at) ?? formatTimestamp(off.last_sync_at)}.`
          : "Enabled; awaiting initial offsite sync.",
      provenance: backupProv,
      provenanceLabel: backupProvLabel,
      linkTo: "/backups",
      linkLabel: "Open Backups",
      details: [
        { label: "Enabled", value: off.enabled ? "yes" : "no" },
        { label: "Endpoint Host", value: off.endpoint_host ?? "—", mono: true },
        { label: "Auto-Copy", value: off.auto_copy ? "enabled" : "disabled" },
        { label: "Credentials (0600)", value: off.credentials_custody_ok ? "ok" : (off.credentials_custody_error ?? "error") },
        { label: "Initialized", value: off.repo_initialized ? "yes" : "no" },
        { label: "Last Sync", value: formatTimestamp(off.last_sync_at), mono: true },
        { label: "Last Copied / Skipped", value: off.last_copied_count != null ? `${off.last_copied_count} / ${off.last_skipped_count ?? 0}` : "—", mono: true },
      ],
    });
  }

  return components;
}

/**
 * Strict honesty rule: "Operational" is ONLY returned when every critical
 * component is verified healthy and there are zero active warnings or offline/unknown states.
 */
export function deriveOverallHealth(
  components: InfrastructureComponent[],
  status: SystemStatusResponse | undefined,
  warningCount: number,
  hasCriticalWarning: boolean,
): OverallHealthSummary {
  const criticalComponents = components.filter((c) => c.critical);
  const agent = components.find((c) => c.id === "agent");

  if (status && !status.agent_reachable) {
    return {
      label: "Agent Offline",
      tone: "critical",
      description: "Execution agent is unreachable. Live host, container, and ingress verification is unavailable.",
    };
  }

  if (criticalComponents.some((c) => c.tone === "critical") || hasCriticalWarning) {
    return {
      label: "Degraded",
      tone: "critical",
      description: "One or more critical components reported a failure or critical warning.",
    };
  }

  if (
    criticalComponents.some((c) => c.tone === "unknown" || c.tone === "neutral") ||
    agent?.provenance === "loading" ||
    agent?.provenance === "unavailable"
  ) {
    return {
      label: "Unknown",
      tone: "warning",
      description: "Not all critical components could be verified. Unknown status is never reported as Operational.",
    };
  }

  if (criticalComponents.some((c) => c.tone === "warning") || warningCount > 0) {
    return {
      label: "Attention",
      tone: "warning",
      description: "Critical services are reachable, with warnings or cached/fallback data requiring review.",
    };
  }

  return {
    label: "Operational",
    tone: "healthy",
    description: "All verified critical components are healthy with zero active warnings.",
  };
}
