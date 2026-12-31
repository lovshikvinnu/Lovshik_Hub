import type { BackupScheduleResponse } from "../../api/types";
import { SkeletonRows } from "../../components/Skeleton";
import { StateBadge } from "../../components/StateBadge";
import { formatTimestamp } from "../../lib/format";

export const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function SchedulesSection({
  schedules,
  loading,
  onCreate,
  onToggle,
  onEdit,
  onDelete,
}: {
  schedules: BackupScheduleResponse[];
  loading: boolean;
  onCreate: () => void;
  onToggle: (schedule: BackupScheduleResponse) => void;
  onEdit: (schedule: BackupScheduleResponse) => void;
  onDelete: (schedule: BackupScheduleResponse) => void;
}) {
  return (
    <section className="ui-panel overflow-hidden text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
        <h2 className="text-[13px] font-semibold text-ink">Backup Schedules (UTC)</h2>
        <button
          type="button"
          onClick={onCreate}
          className="ui-btn-primary py-1 text-[11px]"
        >
          New Schedule
        </button>
      </div>

      {loading ? (
        <SkeletonRows rows={3} columns={5} />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th scope="col" className="ui-th">Name</th>
                <th scope="col" className="ui-th">Enabled</th>
                <th scope="col" className="ui-th">Scope</th>
                <th scope="col" className="ui-th">Cadence</th>
                <th scope="col" className="ui-th">Retention (L/D/W/M)</th>
                <th scope="col" className="ui-th">Next Run (UTC)</th>
                <th scope="col" className="ui-th">Last</th>
                <th scope="col" className="ui-th sticky right-0 bg-surface text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-hairline">
              {schedules.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-ink-muted">
                    No schedules configured.
                  </td>
                </tr>
              ) : (
                schedules.map((s) => (
                  <tr key={s.id} className="group hover:bg-subtle">
                    <td className="ui-td font-medium text-ink">{s.name}</td>
                    <td className="ui-td">
                      <button
                        type="button"
                        onClick={() => onToggle(s)}
                        className={`rounded border px-2 py-0.5 text-[10px] font-medium leading-none transition-colors ${
                          s.enabled
                            ? "border-[var(--status-healthy-border)] bg-[var(--status-healthy-bg)] text-[var(--status-healthy-text)] hover:opacity-85"
                            : "border-hairline bg-canvas text-ink-muted hover:text-ink-secondary"
                        }`}
                      >
                        {s.enabled ? "Enabled" : "Paused"}
                      </button>
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {s.layer}
                      {s.app_id ? ` / ${s.app_id}` : ""}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {s.schedule_kind === "interval_hours"
                        ? `every ${s.interval_hours}h`
                        : s.schedule_kind === "daily_utc"
                          ? `daily ${s.time_utc}`
                          : `${DAY_NAMES[s.day_of_week ?? 0]} ${s.time_utc}`}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {s.keep_last}/{s.keep_daily}/{s.keep_weekly}/{s.keep_monthly}
                      {s.auto_prune && (
                        <span className="ml-1.5 rounded border border-[var(--status-warning-border)] bg-[var(--status-warning-bg)] px-1 py-0.5 text-[10px] text-[var(--status-warning-text)]">
                          auto-prune
                        </span>
                      )}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {formatTimestamp(s.next_run_at)}
                    </td>
                    <td className="ui-td whitespace-nowrap">
                      {s.last_status ? <StateBadge value={s.last_status} /> : "—"}
                    </td>
                    <td className="ui-td sticky right-0 whitespace-nowrap bg-surface text-right group-hover:bg-subtle">
                      <div className="inline-flex items-center gap-3 text-[11px]">
                        <button
                          type="button"
                          onClick={() => onEdit(s)}
                          className="font-medium text-[var(--status-info-text)] transition-colors hover:text-ink"
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          onClick={() => onDelete(s)}
                          className="font-medium text-[var(--status-critical-text)] transition-colors hover:text-ink"
                        >
                          Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
