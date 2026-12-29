import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Lock, Plus, ServerOff, Trash2 } from "lucide-react";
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
        icon={<ServerOff className="h-5 w-5 text-[var(--status-warning)]" strokeWidth={1.5} />}
        title="Secrets backend unavailable"
        description="The execution agent or SOPS/age backend is currently unavailable."
        action={
          <button
            type="button"
            onClick={() => void query.refetch()}
            className="ui-btn-secondary"
          >
            Retry
          </button>
        }
      />
    );
  }
  if (query.isLoading) {
    return (
      <div className="py-12 text-center text-xs text-ink-secondary">
        Loading secret metadata…
      </div>
    );
  }
  if (query.error != null) {
    return <ProblemAlert error={query.error} />;
  }
  const data = query.data;
  if (!data) return null;

  const isDeletingRequired =
    deletingKey !== null && data.required_secrets.includes(deletingKey);

  return (
    <div className="space-y-5 text-xs">
      <div className="flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-info)] bg-subtle px-3.5 py-2.5 text-ink-secondary">
        <Lock
          className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-info)]"
          strokeWidth={1.75}
        />
        <p>
          Encrypted via SOPS + age by <span className="font-mono text-ink">hub-agent</span>. Values
          are strictly write-only and cannot be retrieved after saving.
        </p>
      </div>

      {data.missing_required.length > 0 && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-critical)] bg-subtle px-3.5 py-2.5 text-ink"
        >
          <AlertTriangle
            className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-critical)]"
            strokeWidth={1.75}
          />
          <p className="text-ink-secondary">
            Missing required secret(s):{" "}
            <span className="font-mono font-medium text-[var(--status-critical-text)]">
              {data.missing_required.join(", ")}
            </span>
            . Deployments will fail pre-flight until these keys are provided.
          </p>
        </div>
      )}

      {data.pending_redeploy && (
        <div className="flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-warning)] bg-subtle px-3.5 py-2.5 text-ink">
          <AlertTriangle
            className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-warning)]"
            strokeWidth={1.75}
          />
          <p className="text-ink-secondary">
            Secrets changed since the last succeeded deployment. Redeploy or restart to inject
            updated values.
          </p>
        </div>
      )}

      <div className="ui-panel grid divide-y divide-hairline overflow-hidden sm:grid-cols-3 sm:divide-x sm:divide-y-0">
        {[
          { label: "SOPS Configured", ok: data.sops_configured },
          { label: "SOPS Available", ok: data.sops_available },
          { label: "age Key Ready", ok: data.age_key_ready },
        ].map((item) => (
          <div key={item.label} className="flex items-center justify-between px-4 py-2.5">
            <span className="text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
              {item.label}
            </span>
            <StateBadge value={item.ok ? "success" : "error"} />
          </div>
        ))}
      </div>

      <section className="ui-panel overflow-hidden">
        <div className="flex items-center justify-between border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-ink">Secret Key Status (Write-Only)</h2>
          <span className="text-[11px] text-ink-muted">
            {data.file_exists ? "Encrypted file present" : "No encrypted file"}
          </span>
        </div>
        {statusRows.length === 0 ? (
          <div className="py-8 text-center text-ink-muted">
            No required or configured secret keys.
          </div>
        ) : (
          <table className="w-full text-left text-xs">
            <thead className="border-b border-hairline bg-surface">
              <tr>
                <th className="ui-th">Key Name</th>
                <th className="ui-th">Status</th>
                <th className="ui-th text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-hairline">
              {statusRows.map((item) => (
                <tr key={item.key} className="hover:bg-subtle">
                  <td className="ui-td ui-mono-id text-ink">{item.key}</td>
                  <td className="ui-td">
                    <span className="inline-flex items-center gap-2">
                      <StateBadge value={item.badge} />
                      <span className="text-ink-secondary">{item.statusLabel}</span>
                    </span>
                  </td>
                  <td className="ui-td text-right">
                    {item.canDelete && (
                      <button
                        type="button"
                        onClick={() => {
                          setDeleteReason("");
                          setDeletingKey(item.key);
                        }}
                        className="ui-btn-danger py-1 text-[11px]"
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
        <div
          role="status"
          className="rounded-md border border-hairline border-l-2 border-l-[var(--status-healthy)] bg-subtle px-3.5 py-2.5 text-ink"
        >
          {notice}
        </div>
      )}

      <form onSubmit={(ev) => void handleSubmit(ev)} className="ui-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-ink">Add / Update Secrets</h2>
          <div className="flex items-center gap-2">
            {data.missing_required.length > 0 && (
              <button
                type="button"
                onClick={addMissingRequiredRows}
                className="ui-btn-secondary py-1 text-[11px] text-[var(--status-warning-text)]"
              >
                Add missing required keys
              </button>
            )}
            <button
              type="button"
              onClick={() => setRows((prev) => [...prev, { key: "", value: "" }])}
              className="ui-btn-secondary py-1 text-[11px]"
            >
              <Plus className="h-3 w-3" strokeWidth={2} />
              Add row
            </button>
          </div>
        </div>

        <div className="space-y-4 p-4">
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
                  className="ui-input w-1/3 py-1.5 font-mono text-xs"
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
                      prev.map((item, i) =>
                        i === idx ? { ...item, value: ev.target.value } : item,
                      ),
                    )
                  }
                  className="ui-input flex-1 py-1.5 font-mono text-xs"
                />
                {rows.length > 1 && (
                  <button
                    type="button"
                    aria-label={`Remove secret row ${idx + 1}`}
                    onClick={() => setRows((prev) => prev.filter((_, i) => i !== idx))}
                    className="rounded-md p-1.5 text-ink-muted transition-colors hover:bg-subtle hover:text-[var(--status-critical-text)]"
                  >
                    <Trash2 className="h-3.5 w-3.5" strokeWidth={1.75} />
                  </button>
                )}
              </div>
            ))}
          </div>

          <div className="max-w-lg border-t border-hairline pt-4">
            <label htmlFor="secret-reason" className="ui-label">
              Reason (required)
            </label>
            <input
              id="secret-reason"
              type="text"
              required
              value={reason}
              onChange={(ev) => setReason(ev.target.value)}
              placeholder="Rotate database credentials"
              className="ui-input py-1.5 text-xs"
            />
          </div>

          <div>
            <button type="submit" disabled={saving} className="ui-btn-primary">
              {saving ? "Encrypting…" : "Save secrets"}
            </button>
          </div>
        </div>
      </form>

      <Modal
        open={Boolean(deletingKey)}
        onClose={() => setDeletingKey(null)}
        title={deletingKey ? `Delete secret ${deletingKey}?` : "Delete secret?"}
      >
        <div className="space-y-4 text-xs">
          {isDeletingRequired && (
            <div className="rounded-md border border-hairline border-l-2 border-l-[var(--status-warning)] bg-subtle p-3 text-[var(--status-warning-text)]">
              Warning: <span className="font-mono">{deletingKey}</span> is declared as a{" "}
              <strong className="font-medium">required</strong> secret in{" "}
              <span className="font-mono">hub-app.yaml</span>. Deleting it will block future
              deployments until re-added.
            </div>
          )}
          <p className="text-ink-secondary">
            This permanently removes <span className="font-mono text-ink">{deletingKey}</span> from
            the encrypted secrets file. If it is the last key, the encrypted file is deleted.
          </p>
          <div>
            <label htmlFor="del-secret-reason" className="ui-label">
              Reason (optional)
            </label>
            <input
              id="del-secret-reason"
              type="text"
              value={deleteReason}
              onChange={(ev) => setDeleteReason(ev.target.value)}
              className="ui-input py-1.5 text-xs"
            />
          </div>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={() => setDeletingKey(null)} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={saving}
              onClick={() => void handleDeleteConfirm()}
              className="inline-flex items-center justify-center rounded-md bg-[var(--status-critical)] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626] disabled:opacity-50"
            >
              Confirm delete
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
