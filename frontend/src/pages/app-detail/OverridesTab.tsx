import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Plus, RotateCcw, Trash2 } from "lucide-react";
import { HubProblemError } from "../../api/client";
import { overridesApi } from "../../api/endpoints";
import type { AppDetail, AppOverrideVersion, OverridePutRequest } from "../../api/types";
import { CursorLoadMore } from "../../components/CursorLoadMore";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";

interface EnvRow {
  key: string;
  value: string;
}

function formatCell(val: unknown): string {
  if (val === undefined || val === null) return "—";
  if (typeof val === "object") return JSON.stringify(val);
  return String(val);
}

function formatTs(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function OverridesTab({ app }: { app: AppDetail }) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["overrides", app.app_id],
    queryFn: () => overridesApi.get(app.app_id),
  });

  const [showHistory, setShowHistory] = useState(false);
  const [expandedHistoryId, setExpandedHistoryId] = useState<string | null>(null);
  const historyQuery = useInfiniteQuery({
    queryKey: ["overrides-history", app.app_id],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      overridesApi.history(app.app_id, { limit: 20, cursor: pageParam }),
    getNextPageParam: (lastPage) =>
      lastPage.pagination.has_more ? lastPage.pagination.next_cursor : undefined,
    enabled: showHistory,
  });

  const [memoryMb, setMemoryMb] = useState("");
  const [cpus, setCpus] = useState("");
  const [logMaxSize, setLogMaxSize] = useState("");
  const [logMaxFile, setLogMaxFile] = useState("");
  const [hcWaitTimeout, setHcWaitTimeout] = useState("");
  const [hcPollInterval, setHcPollInterval] = useState("");
  const [envRows, setEnvRows] = useState<EnvRow[]>([]);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [resetOpen, setResetOpen] = useState(false);
  const [resetReason, setResetReason] = useState("");

  function seedFromData(active: AppOverrideVersion | null) {
    const ovr = active?.overrides ?? {};
    setMemoryMb(ovr.resources?.memory_mb !== undefined ? String(ovr.resources.memory_mb) : "");
    setCpus(ovr.resources?.cpus !== undefined ? String(ovr.resources.cpus) : "");
    setLogMaxSize(ovr.logging?.max_size ?? "");
    setLogMaxFile(ovr.logging?.max_file !== undefined ? String(ovr.logging.max_file) : "");
    setHcWaitTimeout(
      ovr.healthcheck?.wait_timeout_s !== undefined
        ? String(ovr.healthcheck.wait_timeout_s)
        : "",
    );
    setHcPollInterval(
      ovr.healthcheck?.poll_interval_s !== undefined
        ? String(ovr.healthcheck.poll_interval_s)
        : "",
    );
    const entries = Object.entries(ovr.env ?? {}).map(([key, value]) => ({
      key,
      value: String(value),
    }));
    setEnvRows(entries);
  }

  useEffect(() => {
    if (query.data) {
      seedFromData(query.data.active_override);
    }
  }, [query.data]);

  const historyItems = useMemo(
    () => historyQuery.data?.pages.flatMap((p) => p.items) ?? [],
    [historyQuery.data],
  );

  async function handleSubmit(ev: FormEvent) {
    ev.preventDefault();
    if (!query.data) return;
    setError(null);
    setNotice(null);

    const overrides: OverridePutRequest["overrides"] = {};
    if (memoryMb.trim() || cpus.trim()) {
      overrides.resources = {};
      if (memoryMb.trim()) overrides.resources.memory_mb = Number(memoryMb.trim());
      if (cpus.trim()) overrides.resources.cpus = Number(cpus.trim());
    }
    if (logMaxSize.trim() || logMaxFile.trim()) {
      overrides.logging = {};
      if (logMaxSize.trim()) overrides.logging.max_size = logMaxSize.trim();
      if (logMaxFile.trim()) overrides.logging.max_file = Number(logMaxFile.trim());
    }
    if (hcWaitTimeout.trim() || hcPollInterval.trim()) {
      overrides.healthcheck = {};
      if (hcWaitTimeout.trim()) overrides.healthcheck.wait_timeout_s = Number(hcWaitTimeout.trim());
      if (hcPollInterval.trim()) {
        overrides.healthcheck.poll_interval_s = Number(hcPollInterval.trim());
      }
    }
    const envEntries: Record<string, string> = {};
    for (const row of envRows) {
      const k = row.key.trim();
      if (k) envEntries[k] = row.value;
    }
    if (Object.keys(envEntries).length > 0) {
      overrides.env = envEntries;
    }

    setSaving(true);
    try {
      const updated = await overridesApi.put(app.app_id, {
        overrides,
        reason: reason.trim(),
        expected_version: query.data.active_version ?? 0,
      });
      setReason("");
      setNotice(`Saved override version v${updated.active_version ?? 0}.`);
      await queryClient.invalidateQueries({ queryKey: ["overrides", app.app_id] });
      await queryClient.invalidateQueries({ queryKey: ["overrides-history", app.app_id] });
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  async function handleResetConfirm() {
    setError(null);
    setNotice(null);
    setSaving(true);
    try {
      await overridesApi.reset(app.app_id, resetReason);
      setResetOpen(false);
      setResetReason("");
      setNotice("Active overrides reset to manifest defaults.");
      await queryClient.invalidateQueries({ queryKey: ["overrides", app.app_id] });
      await queryClient.invalidateQueries({ queryKey: ["overrides-history", app.app_id] });
    } catch (err) {
      setResetOpen(false);
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  const isConflict = error instanceof HubProblemError && error.status === 409;

  if (query.isLoading) {
    return <div className="py-12 text-center text-sm text-slate-400">Loading overrides…</div>;
  }
  if (query.error != null) {
    return <ProblemAlert error={query.error} />;
  }
  const data = query.data;
  if (!data) return null;

  return (
    <div className="space-y-6 text-xs">
      {data.pending_redeploy && (
        <div className="flex items-start gap-2.5 rounded-lg border border-amber-500/40 bg-amber-950/30 p-3 text-amber-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <p>
            Saved overrides differ from the last succeeded deployment. Deploy or restart to apply
            them.
          </p>
        </div>
      )}

      {data.clamped_fields.length > 0 && (
        <div className="flex items-start gap-2.5 rounded-lg border border-amber-500/40 bg-amber-950/40 p-3 text-amber-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <p>
            Some values are clamped downward by active Tier-1 limits:{" "}
            <span className="font-mono">{data.clamped_fields.join(", ")}</span>.
          </p>
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        {[
          { label: "Active Version", value: data.active_version ? `v${data.active_version}` : "None" },
          { label: "Max Memory (MB)", value: data.tier1_limits.max_memory_mb },
          { label: "Max CPUs", value: data.tier1_limits.max_cpus },
          { label: "Max Health Wait (s)", value: data.tier1_limits.deploy_health_timeout_max_s },
          { label: "Max Log File Count", value: data.tier1_limits.log_max_file_max },
        ].map((item) => (
          <div
            key={item.label}
            className="rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2.5"
          >
            <div className="text-[10px] font-medium uppercase tracking-wider text-slate-500">
              {item.label}
            </div>
            <div className="mt-1 font-mono text-sm font-semibold text-slate-100 tabular-nums">
              {item.value}
            </div>
          </div>
        ))}
      </div>

      <section className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/50">
        <div className="border-b border-slate-800 px-4 py-3">
          <h2 className="text-sm font-semibold text-slate-100">3-Tier Effective Diff</h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="px-4 py-2.5 font-medium">Field</th>
                <th className="px-4 py-2.5 font-medium">Manifest (T3)</th>
                <th className="px-4 py-2.5 font-medium">Override (T2)</th>
                <th className="px-4 py-2.5 font-medium">Effective (T1)</th>
                <th className="px-4 py-2.5 font-medium">Source</th>
                <th className="px-4 py-2.5 font-medium">Clamped</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {data.diff.map((row) => (
                <tr key={row.field}>
                  <td className="px-4 py-2.5 font-mono text-slate-200">{row.field}</td>
                  <td className="px-4 py-2.5 font-mono text-slate-400">
                    {formatCell(row.manifest_value)}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-sky-300">
                    {formatCell(row.override_value)}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-slate-100">
                    {formatCell(row.effective_value)}
                  </td>
                  <td className="px-4 py-2.5">
                    <StateBadge value={row.source} />
                  </td>
                  <td className="px-4 py-2.5">
                    {row.clamped ? <StateBadge value="clamped" /> : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {error != null && (
        <div className="space-y-2">
          <ProblemAlert error={error} />
          {isConflict && (
            <button
              type="button"
              onClick={() => {
                setError(null);
                void query.refetch();
              }}
              className="rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 font-medium text-slate-200 hover:bg-slate-800"
            >
              Reload latest
            </button>
          )}
        </div>
      )}
      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-4 py-2.5 text-emerald-200">
          {notice}
        </div>
      )}

      <form
        onSubmit={(ev) => void handleSubmit(ev)}
        className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-100">Edit Sparse Overrides</h2>
          <button
            type="button"
            disabled={data.active_version === null || saving}
            onClick={() => setResetOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-md border border-rose-500/40 px-3 py-1.5 font-medium text-rose-200 hover:bg-rose-900/30 disabled:opacity-40"
          >
            <RotateCcw className="h-3.5 w-3.5" />
            Reset Overrides
          </button>
        </div>

        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <label htmlFor="ovr-mem" className="mb-1 block font-medium text-slate-300">
              resources.memory_mb (64–{data.tier1_limits.max_memory_mb})
            </label>
            <input
              id="ovr-mem"
              type="number"
              step={1}
              value={memoryMb}
              onChange={(ev) => setMemoryMb(ev.target.value)}
              placeholder="Leave blank for manifest"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100 tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="ovr-cpus" className="mb-1 block font-medium text-slate-300">
              resources.cpus (0.1–{data.tier1_limits.max_cpus})
            </label>
            <input
              id="ovr-cpus"
              type="number"
              step="0.1"
              value={cpus}
              onChange={(ev) => setCpus(ev.target.value)}
              placeholder="Leave blank for manifest"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100 tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="ovr-log-size" className="mb-1 block font-medium text-slate-300">
              logging.max_size (e.g. 10m, max 50m)
            </label>
            <input
              id="ovr-log-size"
              type="text"
              value={logMaxSize}
              onChange={(ev) => setLogMaxSize(ev.target.value)}
              placeholder="10m"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
            />
          </div>
          <div>
            <label htmlFor="ovr-log-file" className="mb-1 block font-medium text-slate-300">
              logging.max_file (1–{data.tier1_limits.log_max_file_max})
            </label>
            <input
              id="ovr-log-file"
              type="number"
              step={1}
              value={logMaxFile}
              onChange={(ev) => setLogMaxFile(ev.target.value)}
              placeholder="3"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100 tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="ovr-hc-wait" className="mb-1 block font-medium text-slate-300">
              healthcheck.wait_timeout_s (10–{data.tier1_limits.deploy_health_timeout_max_s})
            </label>
            <input
              id="ovr-hc-wait"
              type="number"
              step={1}
              value={hcWaitTimeout}
              onChange={(ev) => setHcWaitTimeout(ev.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100 tabular-nums"
            />
          </div>
          <div>
            <label htmlFor="ovr-hc-poll" className="mb-1 block font-medium text-slate-300">
              healthcheck.poll_interval_s (2–30)
            </label>
            <input
              id="ovr-hc-poll"
              type="number"
              step={1}
              value={hcPollInterval}
              onChange={(ev) => setHcPollInterval(ev.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100 tabular-nums"
            />
          </div>
        </div>

        <div className="space-y-2 border-t border-slate-800 pt-4">
          <div className="flex items-center justify-between">
            <div>
              <div className="font-medium text-slate-200">Non-secret env overrides</div>
              <p className="text-[11px] text-slate-500">
                Secret and reserved keys (PATH, LD_*, DOCKER_*, GIT_*, SOPS_*, HUB_*) are rejected.
              </p>
            </div>
            <button
              type="button"
              onClick={() => setEnvRows((prev) => [...prev, { key: "", value: "" }])}
              className="inline-flex items-center gap-1 rounded border border-slate-700 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-800"
            >
              <Plus className="h-3 w-3" />
              Add env var
            </button>
          </div>
          {envRows.map((row, idx) => (
            <div key={idx} className="flex items-center gap-2">
              <input
                type="text"
                aria-label={`Env key ${idx + 1}`}
                placeholder="KEY_NAME"
                value={row.key}
                onChange={(ev) =>
                  setEnvRows((prev) =>
                    prev.map((item, i) => (i === idx ? { ...item, key: ev.target.value } : item)),
                  )
                }
                className="w-1/3 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
              />
              <input
                type="text"
                aria-label={`Env value ${idx + 1}`}
                placeholder="value"
                value={row.value}
                onChange={(ev) =>
                  setEnvRows((prev) =>
                    prev.map((item, i) => (i === idx ? { ...item, value: ev.target.value } : item)),
                  )
                }
                className="flex-1 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
              />
              <button
                type="button"
                aria-label={`Remove env row ${idx + 1}`}
                onClick={() => setEnvRows((prev) => prev.filter((_, i) => i !== idx))}
                className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-rose-300"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>

        <div className="max-w-lg border-t border-slate-800 pt-4">
          <label htmlFor="ovr-reason" className="mb-1 block font-medium text-slate-300">
            Reason (required)
          </label>
          <input
            id="ovr-reason"
            type="text"
            required
            value={reason}
            onChange={(ev) => setReason(ev.target.value)}
            placeholder="Tune memory ceiling for peak traffic"
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
          />
        </div>

        <div>
          <button
            type="submit"
            disabled={saving}
            className="rounded-md bg-sky-500 px-4 py-2 font-medium text-slate-950 hover:bg-sky-400 disabled:opacity-50"
          >
            {saving ? "Saving…" : `Save Overrides (v${(data.active_version ?? 0) + 1})`}
          </button>
        </div>
      </form>

      <section className="rounded-xl border border-slate-800 bg-slate-900/50">
        <button
          type="button"
          onClick={() => setShowHistory((prev) => !prev)}
          className="flex w-full items-center justify-between px-4 py-3 text-left font-semibold text-slate-200 hover:bg-slate-800/30"
        >
          <span>Version History</span>
          <span className="text-xs font-normal text-slate-400">
            {showHistory ? "Hide" : "Show"}
          </span>
        </button>

        {showHistory && (
          <div className="border-t border-slate-800">
            {historyQuery.error != null && (
              <div className="p-4">
                <ProblemAlert error={historyQuery.error} />
              </div>
            )}
            {historyQuery.isLoading ? (
              <div className="py-6 text-center text-slate-400">Loading history…</div>
            ) : historyItems.length === 0 ? (
              <div className="py-6 text-center text-slate-500">No override history yet.</div>
            ) : (
              <div>
                <div className="divide-y divide-slate-800/70">
                  {historyItems.map((item) => {
                    const expanded = expandedHistoryId === item.id;
                    return (
                      <div key={item.id} className="px-4 py-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="space-y-0.5">
                            <div className="font-mono font-semibold text-slate-100">
                              v{item.version}{" "}
                              <span className="font-normal text-slate-400">
                                ({item.overrides_sha256.slice(0, 12)})
                              </span>
                            </div>
                            <div className="text-slate-300">{item.reason}</div>
                            <div className="font-mono text-[11px] text-slate-500">
                              changed: {item.changed_fields.join(", ") || "—"} •{" "}
                              {formatTs(item.created_at)}
                              {item.superseded_at ? ` • superseded ${formatTs(item.superseded_at)}` : " • active"}
                            </div>
                          </div>
                          <button
                            type="button"
                            onClick={() => setExpandedHistoryId(expanded ? null : item.id)}
                            className="rounded border border-slate-700 px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                          >
                            {expanded ? "Hide JSON" : "View JSON"}
                          </button>
                        </div>
                        {expanded && (
                          <pre className="mt-2 overflow-x-auto rounded border border-slate-800 bg-slate-950 p-3 font-mono text-[11px] text-slate-200">
                            {JSON.stringify(item.overrides, null, 2)}
                          </pre>
                        )}
                      </div>
                    );
                  })}
                </div>
                <CursorLoadMore
                  hasMore={Boolean(historyQuery.hasNextPage)}
                  loading={historyQuery.isFetchingNextPage}
                  onLoadMore={() => void historyQuery.fetchNextPage()}
                  loadedCount={historyItems.length}
                />
              </div>
            )}
          </div>
        )}
      </section>

      <Modal
        open={resetOpen}
        onClose={() => setResetOpen(false)}
        title="Reset Overrides to Manifest Defaults"
      >
        <div className="space-y-4 text-xs">
          <p className="text-slate-300">
            This supersedes the active override version. History remains immutable.
          </p>
          <div>
            <label htmlFor="reset-ovr-reason" className="mb-1 block font-medium text-slate-300">
              Reason (optional)
            </label>
            <input
              id="reset-ovr-reason"
              type="text"
              value={resetReason}
              onChange={(ev) => setResetReason(ev.target.value)}
              placeholder="Return to manifest defaults"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
            />
          </div>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setResetOpen(false)}
              className="rounded-md border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={saving}
              onClick={() => void handleResetConfirm()}
              className="rounded-md bg-rose-600 px-3.5 py-1.5 font-medium text-white hover:bg-rose-500 disabled:opacity-50"
            >
              Confirm reset
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
