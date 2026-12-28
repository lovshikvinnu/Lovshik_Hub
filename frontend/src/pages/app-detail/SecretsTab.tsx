import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, KeyRound, Lock, Plus, ServerOff, Trash2 } from "lucide-react";
import { HubProblemError } from "../../api/client";
import { secretsApi } from "../../api/endpoints";
import type { AppDetail } from "../../api/types";
import { EmptyState } from "../../components/EmptyState";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";

interface SecretInputRow {
  key: string;
  value: string;
}

export function SecretsTab({ app }: { app: AppDetail }) {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["secrets", app.app_id],
    queryFn: () => secretsApi.get(app.app_id),
  });

  // Strictly local component state; cleared on submit success AND on unmount.
  const [rows, setRows] = useState<SecretInputRow[]>([{ key: "", value: "" }]);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const [deleteReason, setDeleteReason] = useState("");

  useEffect(() => {
    return () => {
      setRows([]);
    };
  }, []);

  const isUnavailable =
    query.error instanceof HubProblemError &&
    (query.error.status === 503 || query.error.code === "AGENT_UNAVAILABLE");

  const statusRows = useMemo(() => {
    const data = query.data;
    if (!data) return [];
    const out: Array<{ key: string; statusLabel: string; badge: string; canDelete: boolean }> = [];
    const missingSet = new Set(data.missing_required);
    for (const s of data.secrets) {
      out.push({
        key: s.key,
        statusLabel: s.is_required ? "Required & Configured" : "Optional / Extra",
        badge: s.is_required ? "success" : "override",
        canDelete: true,
      });
    }
    for (const key of data.missing_required) {
      if (missingSet.has(key)) {
        out.push({
          key,
          statusLabel: "Missing Required",
          badge: "missing",
          canDelete: false,
        });
      }
    }
    out.sort((a, b) => a.key.localeCompare(b.key));
    return out;
  }, [query.data]);

  async function handleSubmit(ev: FormEvent) {
    ev.preventDefault();
    setError(null);
    setNotice(null);

    const payloadSecrets: Record<string, string> = {};
    for (const row of rows) {
      const k = row.key.trim();
      if (k) payloadSecrets[k] = row.value;
    }
    if (Object.keys(payloadSecrets).length === 0) return;

    setSaving(true);
    try {
      const updated = await secretsApi.upsert(app.app_id, {
        secrets: payloadSecrets,
        reason: reason.trim(),
      });
      // Immediately clear plaintext password inputs from React state.
      setRows([{ key: "", value: "" }]);
      setReason("");
      setNotice(
        `Saved encrypted secrets (${updated.configured_keys.length} key${updated.configured_keys.length === 1 ? "" : "s"} configured).`,
      );
      await queryClient.invalidateQueries({ queryKey: ["secrets", app.app_id] });
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  async function handleDeleteConfirm() {
    if (!deletingKey) return;
    setError(null);
    setNotice(null);
    setSaving(true);
    try {
      await secretsApi.remove(app.app_id, deletingKey, deleteReason);
      setDeletingKey(null);
      setDeleteReason("");
      setNotice(`Secret key ${deletingKey} removed.`);
      await queryClient.invalidateQueries({ queryKey: ["secrets", app.app_id] });
    } catch (err) {
      setDeletingKey(null);
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  function addMissingRequiredRows() {
    if (!query.data) return;
    setRows((prev) => {
      const existing = new Set(prev.map((r) => r.key.trim()).filter(Boolean));
      const base = prev.filter((r) => r.key.trim() || r.value);
      const additions = query.data.missing_required
        .filter((k) => !existing.has(k))
        .map((key) => ({ key, value: "" }));
      const merged = [...base, ...additions];
      return merged.length > 0 ? merged : [{ key: "", value: "" }];
    });
  }

  if (isUnavailable) {
    return (
      <EmptyState
        icon={<ServerOff className="h-5 w-5 text-amber-400" />}
        title="Secrets backend unavailable"
        description="The execution agent or SOPS/age backend is currently unavailable."
        action={
          <button
            type="button"
            onClick={() => void query.refetch()}
            className="rounded-md border border-slate-700 bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
          >
            Retry
          </button>
        }
      />
    );
  }
  if (query.isLoading) {
    return <div className="py-12 text-center text-sm text-slate-400">Loading secret metadata…</div>;
  }
  if (query.error != null) {
    return <ProblemAlert error={query.error} />;
  }
  const data = query.data;
  if (!data) return null;

  const isDeletingRequired =
    deletingKey !== null && data.required_secrets.includes(deletingKey);

  return (
    <div className="space-y-6 text-xs">
      <div className="flex items-start gap-2.5 rounded-lg border border-sky-500/30 bg-sky-950/30 p-3 text-sky-200">
        <Lock className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
        <p>
          Encrypted via SOPS + age by <span className="font-mono">hub-agent</span>. Values are
          strictly write-only and cannot be retrieved after saving.
        </p>
      </div>

      {data.missing_required.length > 0 && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-lg border border-rose-500/40 bg-rose-950/40 p-3 text-rose-200"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <p>
            Missing required secret(s):{" "}
            <span className="font-mono font-semibold">{data.missing_required.join(", ")}</span>.
            Deployments will fail pre-flight until these keys are provided.
          </p>
        </div>
      )}

      {data.pending_redeploy && (
        <div className="flex items-start gap-2.5 rounded-lg border border-amber-500/40 bg-amber-950/30 p-3 text-amber-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
          <p>
            Secrets changed since the last succeeded deployment. Redeploy or restart to inject
            updated values.
          </p>
        </div>
      )}

      <div className="grid grid-cols-3 gap-3">
        {[
          { label: "SOPS Configured", ok: data.sops_configured },
          { label: "SOPS Available", ok: data.sops_available },
          { label: "age Key Ready", ok: data.age_key_ready },
        ].map((item) => (
          <div
            key={item.label}
            className="rounded-lg border border-slate-800 bg-slate-900/60 px-3 py-2.5"
          >
            <div className="text-[10px] font-medium uppercase tracking-wider text-slate-500">
              {item.label}
            </div>
            <div className="mt-1">
              <StateBadge value={item.ok ? "success" : "error"} />
            </div>
          </div>
        ))}
      </div>

      <section className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/50">
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <KeyRound className="h-4 w-4 text-sky-400" />
            Secret Key Status (Write-Only)
          </h2>
          <span className="text-[11px] text-slate-500">
            {data.file_exists ? "Encrypted file present" : "No encrypted file"}
          </span>
        </div>
        {statusRows.length === 0 ? (
          <div className="py-8 text-center text-slate-500">
            No required or configured secret keys.
          </div>
        ) : (
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="px-4 py-2.5 font-medium">Key Name</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {statusRows.map((item) => (
                <tr key={item.key}>
                  <td className="px-4 py-2.5 font-mono text-slate-100">{item.key}</td>
                  <td className="px-4 py-2.5">
                    <span className="inline-flex items-center gap-2">
                      <StateBadge value={item.badge} />
                      <span className="text-slate-300">{item.statusLabel}</span>
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-right">
                    {item.canDelete && (
                      <button
                        type="button"
                        onClick={() => {
                          setDeleteReason("");
                          setDeletingKey(item.key);
                        }}
                        className="rounded border border-rose-500/40 px-2.5 py-1 text-[11px] font-medium text-rose-300 hover:bg-rose-900/30"
                      >
                        Delete
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {error != null && <ProblemAlert error={error} />}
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
          <h2 className="text-sm font-semibold text-slate-100">Add / Update Secrets</h2>
          <div className="flex items-center gap-2">
            {data.missing_required.length > 0 && (
              <button
                type="button"
                onClick={addMissingRequiredRows}
                className="rounded border border-amber-500/40 px-2.5 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-900/30"
              >
                Add missing required keys
              </button>
            )}
            <button
              type="button"
              onClick={() => setRows((prev) => [...prev, { key: "", value: "" }])}
              className="inline-flex items-center gap-1 rounded border border-slate-700 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-800"
            >
              <Plus className="h-3 w-3" />
              Add row
            </button>
          </div>
        </div>

        <div className="space-y-2">
          {rows.map((row, idx) => (
            <div key={idx} className="flex items-center gap-2">
              <input
                type="text"
                aria-label={`Secret key ${idx + 1}`}
                placeholder="SECRET_KEY"
                value={row.key}
                onChange={(ev) =>
                  setRows((prev) =>
                    prev.map((item, i) => (i === idx ? { ...item, key: ev.target.value } : item)),
                  )
                }
                spellCheck={false}
                className="w-1/3 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
              />
              <input
                type="password"
                aria-label={`Secret value ${idx + 1}`}
                autoComplete="new-password"
                spellCheck={false}
                placeholder="Write-only value"
                value={row.value}
                onChange={(ev) =>
                  setRows((prev) =>
                    prev.map((item, i) => (i === idx ? { ...item, value: ev.target.value } : item)),
                  )
                }
                className="flex-1 rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
              />
              {rows.length > 1 && (
                <button
                  type="button"
                  aria-label={`Remove secret row ${idx + 1}`}
                  onClick={() => setRows((prev) => prev.filter((_, i) => i !== idx))}
                  className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-rose-300"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          ))}
        </div>

        <div className="max-w-lg">
          <label htmlFor="secret-reason" className="mb-1 block font-medium text-slate-300">
            Reason (required)
          </label>
          <input
            id="secret-reason"
            type="text"
            required
            value={reason}
            onChange={(ev) => setReason(ev.target.value)}
            placeholder="Rotate database credentials"
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
          />
        </div>

        <button
          type="submit"
          disabled={saving}
          className="rounded-md bg-sky-500 px-4 py-2 font-medium text-slate-950 hover:bg-sky-400 disabled:opacity-50"
        >
          {saving ? "Encrypting…" : "Save secrets"}
        </button>
      </form>

      <Modal
        open={Boolean(deletingKey)}
        onClose={() => setDeletingKey(null)}
        title={deletingKey ? `Delete secret ${deletingKey}?` : "Delete secret?"}
      >
        <div className="space-y-4 text-xs">
          {isDeletingRequired && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-950/40 p-3 text-amber-200">
              Warning: <span className="font-mono">{deletingKey}</span> is declared as a{" "}
              <strong>required</strong> secret in <span className="font-mono">hub-app.yaml</span>.
              Deleting it will block future deployments until re-added.
            </div>
          )}
          <p className="text-slate-300">
            This permanently removes <span className="font-mono">{deletingKey}</span> from the
            encrypted secrets file. If it is the last key, the encrypted file is deleted.
          </p>
          <div>
            <label htmlFor="del-secret-reason" className="mb-1 block font-medium text-slate-300">
              Reason (optional)
            </label>
            <input
              id="del-secret-reason"
              type="text"
              value={deleteReason}
              onChange={(ev) => setDeleteReason(ev.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
            />
          </div>
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setDeletingKey(null)}
              className="rounded-md border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={saving}
              onClick={() => void handleDeleteConfirm()}
              className="rounded-md bg-rose-600 px-3.5 py-1.5 font-medium text-white hover:bg-rose-500 disabled:opacity-50"
            >
              Confirm delete
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
