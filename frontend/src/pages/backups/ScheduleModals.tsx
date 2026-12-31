import type { BackupScheduleResponse } from "../../api/types";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";
import { DAY_NAMES } from "./SchedulesSection";

export function ScheduleModals({
  error,
  schedModalOpen,
  onCloseSched,
  editingSched,
  schedName,
  onSchedNameChange,
  schedEnabled,
  onSchedEnabledChange,
  schedLayer,
  onSchedLayerChange,
  schedAppId,
  onSchedAppIdChange,
  schedKind,
  onSchedKindChange,
  schedIntervalHours,
  onSchedIntervalHoursChange,
  schedTimeUtc,
  onSchedTimeUtcChange,
  schedDayOfWeek,
  onSchedDayOfWeekChange,
  schedKeepLast,
  onSchedKeepLastChange,
  schedKeepDaily,
  onSchedKeepDailyChange,
  schedKeepWeekly,
  onSchedKeepWeeklyChange,
  schedKeepMonthly,
  onSchedKeepMonthlyChange,
  schedAutoPrune,
  onSchedAutoPruneChange,
  onSaveSched,
  savePending,
  deleteSchedTarget,
  onCloseDelete,
  onConfirmDelete,
  deletePending,
}: {
  error?: unknown;
  schedModalOpen: boolean;
  onCloseSched: () => void;
  editingSched: BackupScheduleResponse | null;
  schedName: string;
  onSchedNameChange: (v: string) => void;
  schedEnabled: boolean;
  onSchedEnabledChange: (v: boolean) => void;
  schedLayer: "layer1" | "layer2" | "full";
  onSchedLayerChange: (v: "layer1" | "layer2" | "full") => void;
  schedAppId: string;
  onSchedAppIdChange: (v: string) => void;
  schedKind: "interval_hours" | "daily_utc" | "weekly_utc";
  onSchedKindChange: (v: "interval_hours" | "daily_utc" | "weekly_utc") => void;
  schedIntervalHours: number;
  onSchedIntervalHoursChange: (v: number) => void;
  schedTimeUtc: string;
  onSchedTimeUtcChange: (v: string) => void;
  schedDayOfWeek: number;
  onSchedDayOfWeekChange: (v: number) => void;
  schedKeepLast: number;
  onSchedKeepLastChange: (v: number) => void;
  schedKeepDaily: number;
  onSchedKeepDailyChange: (v: number) => void;
  schedKeepWeekly: number;
  onSchedKeepWeeklyChange: (v: number) => void;
  schedKeepMonthly: number;
  onSchedKeepMonthlyChange: (v: number) => void;
  schedAutoPrune: boolean;
  onSchedAutoPruneChange: (v: boolean) => void;
  onSaveSched: () => void;
  savePending: boolean;
  deleteSchedTarget: BackupScheduleResponse | null;
  onCloseDelete: () => void;
  onConfirmDelete: (id: string) => void;
  deletePending: boolean;
}) {
  return (
    <>
      <Modal
        open={schedModalOpen}
        title={editingSched ? "Edit Backup Schedule" : "Create Backup Schedule"}
        onClose={onCloseSched}
      >
        <div className="space-y-3.5 text-xs">
          {error != null && <ProblemAlert error={error} />}
          <label className="block">
            <span className="ui-label">Schedule Name</span>
            <input
              type="text"
              aria-label="Schedule name"
              value={schedName}
              onChange={(e) => onSchedNameChange(e.target.value)}
              className="ui-input py-1.5 text-xs"
            />
          </label>
          <label className="flex items-center gap-2 text-ink">
            <input
              type="checkbox"
              checked={schedEnabled}
              onChange={(e) => onSchedEnabledChange(e.target.checked)}
            />
            Enabled
          </label>
          {!editingSched && (
            <div className="grid grid-cols-2 gap-3">
              <label className="block">
                <span className="ui-label">Layer</span>
                <select
                  aria-label="Schedule layer"
                  value={schedLayer}
                  onChange={(e) =>
                    onSchedLayerChange(e.target.value as "layer1" | "layer2" | "full")
                  }
                  className="ui-input py-1.5 text-xs"
                >
                  <option value="layer1">layer1</option>
                  <option value="layer2">layer2</option>
                  <option value="full">full</option>
                </select>
              </label>
              {schedLayer !== "layer1" && (
                <label className="block">
                  <span className="ui-label">App ID (optional for full)</span>
                  <input
                    type="text"
                    value={schedAppId}
                    onChange={(e) => onSchedAppIdChange(e.target.value)}
                    className="ui-input py-1.5 font-mono text-xs"
                  />
                </label>
              )}
            </div>
          )}
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="ui-label">Schedule Kind</span>
              <select
                aria-label="Schedule kind"
                value={schedKind}
                onChange={(e) =>
                  onSchedKindChange(
                    e.target.value as "interval_hours" | "daily_utc" | "weekly_utc",
                  )
                }
                className="ui-input py-1.5 text-xs"
              >
                <option value="interval_hours">interval_hours</option>
                <option value="daily_utc">daily_utc</option>
                <option value="weekly_utc">weekly_utc</option>
              </select>
            </label>
            {schedKind === "interval_hours" ? (
              <label className="block">
                <span className="ui-label">Interval (hours)</span>
                <input
                  type="number"
                  min={1}
                  max={720}
                  value={schedIntervalHours}
                  onChange={(e) => onSchedIntervalHoursChange(Number(e.target.value))}
                  className="ui-input py-1.5 font-mono text-xs tabular-nums"
                />
              </label>
            ) : (
              <label className="block">
                <span className="ui-label">Time (UTC HH:MM)</span>
                <input
                  type="text"
                  value={schedTimeUtc}
                  onChange={(e) => onSchedTimeUtcChange(e.target.value)}
                  className="ui-input py-1.5 font-mono text-xs tabular-nums"
                />
              </label>
            )}
          </div>
          {schedKind === "weekly_utc" && (
            <label className="block">
              <span className="ui-label">Day of Week (0=Mon..6=Sun)</span>
              <select
                aria-label="Day of week"
                value={schedDayOfWeek}
                onChange={(e) => onSchedDayOfWeekChange(Number(e.target.value))}
                className="ui-input py-1.5 text-xs"
              >
                {DAY_NAMES.map((name, idx) => (
                  <option key={name} value={idx}>
                    {idx} — {name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <label className="block">
              <span className="ui-label text-[11px]">keep_last</span>
              <input
                type="number"
                min={1}
                value={schedKeepLast}
                onChange={(e) => onSchedKeepLastChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label text-[11px]">daily</span>
              <input
                type="number"
                min={0}
                value={schedKeepDaily}
                onChange={(e) => onSchedKeepDailyChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label text-[11px]">weekly</span>
              <input
                type="number"
                min={0}
                value={schedKeepWeekly}
                onChange={(e) => onSchedKeepWeeklyChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
            <label className="block">
              <span className="ui-label text-[11px]">monthly</span>
              <input
                type="number"
                min={0}
                value={schedKeepMonthly}
                onChange={(e) => onSchedKeepMonthlyChange(Number(e.target.value))}
                className="ui-input py-1.5 font-mono text-xs tabular-nums"
              />
            </label>
          </div>
          <label className="flex items-center gap-2 text-ink">
            <input
              type="checkbox"
              checked={schedAutoPrune}
              onChange={(e) => onSchedAutoPruneChange(e.target.checked)}
            />
            Auto-prune after successful scheduled run
          </label>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={onCloseSched} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={savePending || !schedName.trim()}
              onClick={onSaveSched}
              className="ui-btn-primary"
            >
              Save Schedule
            </button>
          </div>
        </div>
      </Modal>

      <Modal
        open={deleteSchedTarget !== null}
        title="Delete Backup Schedule"
        onClose={onCloseDelete}
      >
        {deleteSchedTarget && (
          <div className="space-y-4 text-xs text-ink-secondary">
            {error != null && <ProblemAlert error={error} />}
            <p>
              Delete schedule{" "}
              <strong className="font-medium text-ink">{deleteSchedTarget.name}</strong>?
              Historical backup records will remain intact.
            </p>
            <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
              <button type="button" onClick={onCloseDelete} className="ui-btn-secondary">
                Cancel
              </button>
              <button
                type="button"
                disabled={deletePending}
                onClick={() => onConfirmDelete(deleteSchedTarget.id)}
                className="ui-btn-danger-solid"
              >
                Delete
              </button>
            </div>
          </div>
        )}
      </Modal>
    </>
  );
}
