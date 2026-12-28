import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Archive, Cpu, HardDrive, MemoryStick, ServerOff } from "lucide-react";
import { observabilityApi } from "../api/endpoints";

const STALE_BACKUP_MS = 48 * 60 * 60 * 1000;

function formatGiB(bytes: number): string {
  return (bytes / (1024 * 1024 * 1024)).toFixed(1);
}

function getBackupBadgeState(backups: { last_succeeded_at: string | null; failed_24h: number } | null | undefined): "failed" | "stale" | "ok" | null {
  if (!backups) return null;
  if (backups.failed_24h > 0) return "failed";
  if (!backups.last_succeeded_at) return "stale";
  const ageMs = Date.now() - new Date(backups.last_succeeded_at).getTime();
  if (Number.isNaN(ageMs) || ageMs > STALE_BACKUP_MS) return "stale";
  return "ok";
}

export function HostTelemetryBar() {
  const query = useQuery({
    queryKey: ["system-status"],
    queryFn: () => observabilityApi.getSystemStatus(),
    refetchInterval: 10_000,
    refetchIntervalInBackground: false,
  });

  const data = query.data;
  if (!data) {
    return null;
  }

  if (!data.agent_reachable) {
    return (
      <Link
        to="/system"
        className="flex items-center justify-between gap-3 border-b border-amber-500/30 bg-amber-950/30 px-4 py-1.5 text-xs text-amber-200 transition hover:bg-amber-950/50 sm:px-6"
      >
        <span className="inline-flex items-center gap-1.5 font-medium">
          <ServerOff className="h-3.5 w-3.5 text-amber-400" />
          Agent Offline (Degraded)
        </span>
        <span className="text-[11px] text-amber-300/80">View system status →</span>
      </Link>
    );
  }

  const rootDisk = data.host?.disks.find((d) => d.mount === "/");
  const hasCritical = data.warnings.some((w) => w.severity === "critical");
  const warnCount = data.warnings.length;
  const backupState = getBackupBadgeState(data.backups);

  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-slate-800/80 bg-slate-900/50 px-4 py-1.5 text-[11px] text-slate-300 sm:px-6">
      <Link
        to="/system"
        className="flex flex-wrap items-center gap-x-4 gap-y-1 transition hover:text-slate-100"
      >
        <span className="inline-flex items-center gap-1 tabular-nums">
          <Cpu className="h-3.5 w-3.5 text-sky-400" />
          <span className="text-slate-400">CPU</span>{" "}
          <span className="font-mono text-slate-100">
            {data.host?.cpu_percent !== null && data.host?.cpu_percent !== undefined
              ? `${data.host.cpu_percent.toFixed(1)}%`
              : "—"}
          </span>
        </span>
        {data.host && (
          <span className="inline-flex items-center gap-1 tabular-nums">
            <MemoryStick className="h-3.5 w-3.5 text-emerald-400" />
            <span className="text-slate-400">RAM</span>{" "}
            <span className="font-mono text-slate-100">
              {formatGiB(data.host.memory.available_bytes)} / {formatGiB(data.host.memory.total_bytes)} GiB
            </span>
          </span>
        )}
        {rootDisk && (
          <span className="inline-flex items-center gap-1 tabular-nums">
            <HardDrive className="h-3.5 w-3.5 text-violet-400" />
            <span className="text-slate-400">/</span>{" "}
            <span className="font-mono text-slate-100">{rootDisk.used_percent.toFixed(1)}%</span>
          </span>
        )}
      </Link>

      <div className="flex items-center gap-3">
        <span className="inline-flex items-center gap-1">
          <span
            className={`h-1.5 w-1.5 rounded-full ${
              data.docker.reachable ? "bg-emerald-400" : "bg-rose-400"
            }`}
          />
          Docker
        </span>
        <span className="inline-flex items-center gap-1">
          <span
            className={`h-1.5 w-1.5 rounded-full ${
              data.caddy.reachable ? "bg-emerald-400" : "bg-amber-400"
            }`}
          />
          Caddy
        </span>
        {backupState === "failed" && (
          <Link
            to="/backups"
            className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-950/60 px-2 py-0.5 font-medium text-rose-200 hover:bg-rose-900/60"
          >
            <Archive className="h-3 w-3" />
            {data.backups!.failed_24h} backup fail{data.backups!.failed_24h === 1 ? "" : "s"}
          </Link>
        )}
        {backupState === "stale" && (
          <Link
            to="/backups"
            className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-950/60 px-2 py-0.5 font-medium text-amber-200 hover:bg-amber-900/60"
          >
            <Archive className="h-3 w-3" />
            Backups stale
          </Link>
        )}
        {warnCount > 0 && (
          <Link
            to="/system"
            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-medium ${
              hasCritical
                ? "border-rose-500/40 bg-rose-950/60 text-rose-200"
                : "border-amber-500/40 bg-amber-950/60 text-amber-200"
            }`}
          >
            <AlertTriangle className="h-3 w-3" />
            {warnCount} {warnCount === 1 ? "warning" : "warnings"}
          </Link>
        )}
      </div>
    </div>
  );
}
