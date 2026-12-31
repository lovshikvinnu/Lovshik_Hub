import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Network } from "lucide-react";
import { portsApi } from "../../api/endpoints";
import type { AppDetail, DeclaredPortView, PortBindScope } from "../../api/types";
import { Banner } from "../../components/Banner";
import { EmptyState } from "../../components/EmptyState";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";
import { SkeletonRows } from "../../components/Skeleton";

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
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  const ports = portsQuery.data ?? [];

  return (
    <div className="space-y-4">
      <Banner tone="info">
        Host port publishing requires explicit Tier-2 approval. Changes take effect on the next
        deploy or restart (no automatic redeploy).
      </Banner>

      {portsQuery.error != null && <ProblemAlert error={portsQuery.error} />}
      {error != null && !editing && !revoking && <ProblemAlert error={error} />}

      {portsQuery.isLoading ? (
        <div className="ui-panel overflow-hidden">
          <SkeletonRows rows={3} columns={5} />
        </div>
      ) : ports.length === 0 ? (
        portsQuery.error != null ? null : (
          <EmptyState
            icon={<Network className="h-5 w-5" strokeWidth={1.5} aria-hidden="true" />}
            title="No ports declared"
            description="This application does not declare any runtime.ports entries in hub-app.yaml."
          />
        )
      ) : (
        <div className="ui-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th scope="col" className="ui-th">Port</th>
                  <th scope="col" className="ui-th">Service</th>
                  <th scope="col" className="ui-th">Container</th>
                  <th scope="col" className="ui-th">Requested</th>
                  <th scope="col" className="ui-th">Approved Binding</th>
                  <th scope="col" className="ui-th">Scope</th>
                  <th scope="col" className="ui-th text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {ports.map((p) => (
                  <tr key={p.port_name} className="hover:bg-subtle">
                    <td className="ui-td ui-mono-id text-ink">{p.port_name}</td>
                    <td className="ui-td ui-mono-id text-ink-secondary">{p.service}</td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                      {p.container_port}/{p.protocol}
                    </td>
                    <td className="ui-td text-ink-secondary">
                      {p.host_expose_requested ? "Yes" : "No"}
                    </td>
                    <td className="ui-td ui-mono-id whitespace-nowrap text-[var(--status-healthy-text)]">
                      {p.approval ? `${p.approval.host_bind_ip}:${p.approval.host_port}` : "—"}
                    </td>
                    <td className="ui-td text-ink-secondary">
                      {p.approval ? p.approval.bind_scope : "—"}
                    </td>
                    <td className="ui-td whitespace-nowrap text-right">
                      <div className="inline-flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => openApprove(p)}
                          className="ui-btn-secondary py-1 text-[11px]"
                        >
                          {p.approval ? "Edit" : "Approve"}
                        </button>
                        {p.approval && (
                          <button
                            type="button"
                            onClick={() => {
                              setError(null);
                              setRevoking(p);
                            }}
                            className="ui-btn-danger py-1 text-[11px]"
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
            <label htmlFor="port-host-port" className="ui-label">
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
              className="ui-input py-1.5 font-mono text-xs tabular-nums"
            />
          </div>

          <div>
            <label htmlFor="port-bind-scope" className="ui-label">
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
              className="ui-input py-1.5 text-xs"
            >
              <option value="loopback">loopback (127.0.0.1 / ::1)</option>
              <option value="lan">lan (RFC 1918 / IPv6 ULA)</option>
              <option value="vpn">vpn (100.64.0.0/10)</option>
              <option value="all_interfaces">all_interfaces (wildcard — forbidden in dev)</option>
            </select>
          </div>

          <div>
            <label htmlFor="port-bind-ip" className="ui-label">
              Host bind IP
            </label>
            <input
              id="port-bind-ip"
              type="text"
              required
              value={hostBindIp}
              onChange={(ev) => setHostBindIp(ev.target.value)}
              className="ui-input py-1.5 font-mono text-xs"
            />
          </div>

          <div>
            <label htmlFor="port-reason" className="ui-label">
              Reason (required)
            </label>
            <input
              id="port-reason"
              type="text"
              required
              value={reason}
              onChange={(ev) => setReason(ev.target.value)}
              placeholder="Local debug metrics port"
              className="ui-input py-1.5 text-xs"
            />
          </div>

          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={() => setEditing(null)} className="ui-btn-secondary">
              Cancel
            </button>
            <button type="submit" disabled={submitting} className="ui-btn-primary">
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
        <div className="space-y-4 text-xs">
          {error != null && <ProblemAlert error={error} />}
          <p className="leading-relaxed text-ink-secondary">
            Revoking this approval prevents the host port from being published on the next deploy or
            restart.
          </p>
          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={() => setRevoking(null)} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="button"
              disabled={submitting}
              onClick={() => void handleRevoke()}
              className="ui-btn-danger-solid"
            >
              Confirm revoke
            </button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
