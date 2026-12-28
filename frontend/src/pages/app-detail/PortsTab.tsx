import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Network, ShieldAlert } from "lucide-react";
import { portsApi } from "../../api/endpoints";
import type { AppDetail, DeclaredPortView, PortBindScope } from "../../api/types";
import { EmptyState } from "../../components/EmptyState";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";

const SCOPE_DEFAULTS: Record<PortBindScope, string> = {
  loopback: "127.0.0.1",
  lan: "192.168.1.10",
  vpn: "100.64.0.1",
  all_interfaces: "0.0.0.0",
};

export function PortsTab({ app }: { app: AppDetail }) {
  const queryClient = useQueryClient();
  const portsQuery = useQuery({
    queryKey: ["ports", app.app_id],
    queryFn: () => portsApi.list(app.app_id),
  });

  const [editing, setEditing] = useState<DeclaredPortView | null>(null);
  const [revoking, setRevoking] = useState<DeclaredPortView | null>(null);
  const [hostPort, setHostPort] = useState("");
  const [bindScope, setBindScope] = useState<PortBindScope>("loopback");
  const [hostBindIp, setHostBindIp] = useState("127.0.0.1");
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  function openApprove(port: DeclaredPortView) {
    setError(null);
    setEditing(port);
    setHostPort(port.approval ? String(port.approval.host_port) : String(port.container_port));
    setBindScope(port.approval ? port.approval.bind_scope : "loopback");
    setHostBindIp(port.approval ? port.approval.host_bind_ip : "127.0.0.1");
    setReason(port.approval ? port.approval.reason : "");
  }

  async function handleSave(ev: FormEvent) {
    ev.preventDefault();
    if (!editing) return;
    setError(null);
    setSubmitting(true);
    try {
      await portsApi.upsertApproval(app.app_id, editing.port_name, {
        host_port: Number(hostPort),
        bind_scope: bindScope,
        host_bind_ip: hostBindIp.trim(),
        reason: reason.trim(),
      });
      setEditing(null);
      await queryClient.invalidateQueries({ queryKey: ["ports", app.app_id] });
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  async function handleRevoke() {
    if (!revoking) return;
    setError(null);
    setSubmitting(true);
    try {
      await portsApi.revokeApproval(app.app_id, revoking.port_name);
      setRevoking(null);
      await queryClient.invalidateQueries({ queryKey: ["ports", app.app_id] });
    } catch (err) {
      setRevoking(null);
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  const ports = portsQuery.data ?? [];

  return (
    <div className="space-y-4">
      <div className="flex items-start gap-2.5 rounded-lg border border-sky-500/30 bg-sky-950/30 p-3 text-xs text-sky-200">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
        <p>
          Host port publishing requires explicit Tier-2 approval. Changes take effect on the next
          deploy or restart (no automatic redeploy).
        </p>
      </div>

      {portsQuery.error != null && <ProblemAlert error={portsQuery.error} />}
      {error != null && !editing && <ProblemAlert error={error} />}

      {portsQuery.isLoading ? (
        <div className="py-12 text-center text-sm text-slate-400">Loading declared ports…</div>
      ) : ports.length === 0 ? (
        <EmptyState
          icon={<Network className="h-5 w-5" />}
          title="No ports declared"
          description="This application does not declare any runtime.ports entries in hub-app.yaml."
        />
      ) : (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/50">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-3 font-medium">Port</th>
                  <th className="px-4 py-3 font-medium">Service</th>
                  <th className="px-4 py-3 font-medium">Container</th>
                  <th className="px-4 py-3 font-medium">Requested</th>
                  <th className="px-4 py-3 font-medium">Approved Binding</th>
                  <th className="px-4 py-3 font-medium">Scope</th>
                  <th className="px-4 py-3 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {ports.map((p) => (
                  <tr key={p.port_name}>
                    <td className="px-4 py-3 font-mono text-slate-100">{p.port_name}</td>
                    <td className="px-4 py-3 font-mono text-slate-300">{p.service}</td>
                    <td className="px-4 py-3 font-mono text-slate-300 tabular-nums">
                      {p.container_port}/{p.protocol}
                    </td>
                    <td className="px-4 py-3 text-slate-400">
                      {p.host_expose_requested ? "Yes" : "No"}
                    </td>
                    <td className="px-4 py-3 font-mono text-emerald-300 tabular-nums">
                      {p.approval ? `${p.approval.host_bind_ip}:${p.approval.host_port}` : "—"}
                    </td>
                    <td className="px-4 py-3 text-slate-300">
                      {p.approval ? p.approval.bind_scope : "—"}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => openApprove(p)}
                          className="rounded border border-sky-500/40 px-2.5 py-1 text-[11px] font-medium text-sky-300 hover:bg-sky-900/30"
                        >
                          {p.approval ? "Edit" : "Approve"}
                        </button>
                        {p.approval && (
                          <button
                            type="button"
                            onClick={() => setRevoking(p)}
                            className="rounded border border-rose-500/40 px-2.5 py-1 text-[11px] font-medium text-rose-300 hover:bg-rose-900/30"
                          >
                            Revoke
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <Modal
        open={Boolean(editing)}
        onClose={() => setEditing(null)}
        title={editing ? `Approve Port: ${editing.port_name}` : "Approve Port"}
        subtitle={
          editing
            ? `${editing.service} container port ${editing.container_port}/${editing.protocol}`
            : undefined
        }
      >
        <form onSubmit={(ev) => void handleSave(ev)} className="space-y-4 text-xs">
          {error != null && <ProblemAlert error={error} />}

          <div>
            <label htmlFor="port-host-port" className="mb-1 block font-medium text-slate-300">
              Host port (1–65535; ports 22, 80, 443 reserved)
            </label>
            <input
              id="port-host-port"
              type="number"
              min={1}
              max={65535}
              required
              value={hostPort}
              onChange={(ev) => setHostPort(ev.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100 tabular-nums"
            />
          </div>

          <div>
            <label htmlFor="port-bind-scope" className="mb-1 block font-medium text-slate-300">
              Bind scope
            </label>
            <select
              id="port-bind-scope"
              value={bindScope}
              onChange={(ev) => {
                const next = ev.target.value as PortBindScope;
                setBindScope(next);
                setHostBindIp(SCOPE_DEFAULTS[next]);
              }}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
            >
              <option value="loopback">loopback (127.0.0.1 / ::1)</option>
              <option value="lan">lan (RFC 1918 / IPv6 ULA)</option>
              <option value="vpn">vpn (100.64.0.0/10)</option>
              <option value="all_interfaces">all_interfaces (wildcard — forbidden in dev)</option>
            </select>
          </div>

          <div>
            <label htmlFor="port-bind-ip" className="mb-1 block font-medium text-slate-300">
              Host bind IP
            </label>
            <input
              id="port-bind-ip"
              type="text"
              required
              value={hostBindIp}
              onChange={(ev) => setHostBindIp(ev.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
            />
          </div>

          <div>
            <label htmlFor="port-reason" className="mb-1 block font-medium text-slate-300">
              Reason (required)
            </label>
            <input
              id="port-reason"
              type="text"
              required
              value={reason}
              onChange={(ev) => setReason(ev.target.value)}
              placeholder="Local debug metrics port"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
            />
          </div>

          <div className="flex justify-end gap-2 border-t border-slate-800 pt-3">
            <button
              type="button"
              onClick={() => setEditing(null)}
              className="rounded-md border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="rounded-md bg-sky-500 px-4 py-1.5 font-medium text-slate-950 hover:bg-sky-400 disabled:opacity-50"
            >
              {submitting ? "Saving…" : "Save approval"}
            </button>
          </div>
        </form>
      </Modal>

      <Modal
        open={Boolean(revoking)}
        onClose={() => setRevoking(null)}
        title={revoking ? `Revoke port ${revoking.port_name}?` : "Revoke port?"}
      >
        <p className="text-xs text-slate-300">
          Revoking this approval prevents the host port from being published on the next deploy or
          restart.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => setRevoking(null)}
            className="rounded-md border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => void handleRevoke()}
            className="rounded-md bg-rose-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-rose-500 disabled:opacity-50"
          >
            Confirm revoke
          </button>
        </div>
      </Modal>
    </div>
  );
}
