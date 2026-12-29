import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Play, RotateCw, Square, Trash2, UploadCloud } from "lucide-react";
import { appsApi, deploymentsApi } from "../../api/endpoints";
import type { AppDetail } from "../../api/types";
import { Modal } from "../../components/Modal";
import { ProblemAlert } from "../../components/ProblemAlert";

function formatTs(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function OverviewLifecycleTab({
  app,
  isDeploymentActive,
  onDeploymentStarted,
}: {
  app: AppDetail;
  isDeploymentActive: boolean;
  onDeploymentStarted: (deploymentId: string) => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [sourceRefOverride, setSourceRefOverride] = useState("");
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [stopOpen, setStopOpen] = useState(false);
  const [unregisterOpen, setUnregisterOpen] = useState(false);
  const [purgeOpen, setPurgeOpen] = useState(false);

  const [confirmAppId, setConfirmAppId] = useState("");
  const [confirmDestroyVolumes, setConfirmDestroyVolumes] = useState(false);
  const [removeImages, setRemoveImages] = useState(false);
  const [removeProjectDir, setRemoveProjectDir] = useState(false);
  const [removeSecrets, setRemoveSecrets] = useState(false);
  const [purgeReason, setPurgeReason] = useState("");

  async function runLifecycle(
    name: string,
    fn: () => Promise<{ deployment_id?: string | null; request_id: string }>,
  ) {
    setError(null);
    setNotice(null);
    setBusyAction(name);
    try {
      const res = await fn();
      if (res.deployment_id) {
        onDeploymentStarted(res.deployment_id);
      } else {
        setNotice(`${name} accepted (request ${res.request_id}).`);
        void queryClient.invalidateQueries({ queryKey: ["app", app.app_id] });
        void queryClient.invalidateQueries({ queryKey: ["runtime", app.app_id] });
      }
    } catch (err) {
      setError(err);
    } finally {
      setBusyAction(null);
    }
  }

  async function handleStopConfirm() {
    setStopOpen(false);
    await runLifecycle("Stop", () => deploymentsApi.stop(app.app_id));
  }

  async function handleUnregisterConfirm() {
    setError(null);
    setBusyAction("Unregister");
    try {
      await appsApi.unregister(app.app_id);
      setUnregisterOpen(false);
      await queryClient.invalidateQueries({ queryKey: ["apps"] });
      navigate("/apps", { replace: true });
    } catch (err) {
      setUnregisterOpen(false);
      setError(err);
    } finally {
      setBusyAction(null);
    }
  }

  async function handlePurgeSubmit(ev: FormEvent) {
    ev.preventDefault();
    if (confirmAppId !== app.app_id || !confirmDestroyVolumes || !purgeReason.trim()) return;
    setError(null);
    setBusyAction("Purge");
    try {
      const res = await deploymentsApi.purge(app.app_id, {
        confirm_app_id: confirmAppId,
        confirm_destroy_volumes: confirmDestroyVolumes,
        remove_images: removeImages,
        remove_project_dir: removeProjectDir,
        remove_secrets: removeSecrets,
        reason: purgeReason.trim(),
      });
      setPurgeOpen(false);
      setNotice(`Purge accepted (request ${res.request_id}).`);
      await queryClient.invalidateQueries({ queryKey: ["apps"] });
      navigate("/apps", { replace: true });
    } catch (err) {
      setPurgeOpen(false);
      setError(err);
    } finally {
      setBusyAction(null);
    }
  }

  const actionsDisabled = isDeploymentActive || busyAction !== null;
  const canPurgeSubmit =
    confirmAppId === app.app_id && confirmDestroyVolumes && Boolean(purgeReason.trim());

  return (
    <div className="space-y-5">
      {error != null && <ProblemAlert error={error} />}
      {notice && (
        <div
          role="status"
          className="rounded-md border border-hairline border-l-2 border-l-[var(--status-healthy)] bg-subtle px-3.5 py-2.5 text-xs text-ink"
        >
          {notice}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <section className="ui-panel overflow-hidden text-xs">
          <div className="border-b border-hairline bg-subtle px-4 py-2.5">
            <h2 className="text-xs font-semibold text-ink">Application Metadata</h2>
          </div>
          <table className="w-full text-left text-xs">
            <tbody className="divide-y divide-hairline">
              <tr>
                <th className="w-36 px-4 py-2.5 font-normal text-ink-muted">Source URL</th>
                <td className="break-all px-4 py-2.5 font-mono text-[11px] text-ink">
                  {app.source_url}
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Source Ref</th>
                <td className="px-4 py-2.5 font-mono text-[11px] text-ink">{app.source_ref}</td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Ingress Subdomain</th>
                <td className="px-4 py-2.5 font-mono text-[11px] text-ink">
                  {app.subdomain ?? "Not set"}{" "}
                  <span className="font-sans text-ink-muted">
                    ({app.routing_enabled ? "enabled" : "disabled"})
                  </span>
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Created</th>
                <td className="px-4 py-2.5 text-ink-secondary tabular-nums">
                  {formatTs(app.created_at)}
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Updated</th>
                <td className="px-4 py-2.5 text-ink-secondary tabular-nums">
                  {formatTs(app.updated_at)}
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Description</th>
                <td className="px-4 py-2.5 text-ink-secondary">
                  {app.description ?? "No description provided."}
                </td>
              </tr>
            </tbody>
          </table>
        </section>

        <section className="ui-panel flex flex-col overflow-hidden text-xs">
          <div className="border-b border-hairline bg-subtle px-4 py-2.5">
            <h2 className="text-xs font-semibold text-ink">Lifecycle Controls</h2>
          </div>
          <div className="flex flex-1 flex-col justify-between gap-4 p-4">
            <div className="space-y-4">
              <p className="text-xs text-ink-secondary">
                Explicit operator actions routed through the restricted execution agent.
              </p>

              {app.source_type === "git" && (
                <div>
                  <label htmlFor="deploy-source-ref" className="ui-label text-[11px]">
                    Optional source_ref override
                  </label>
                  <input
                    id="deploy-source-ref"
                    type="text"
                    value={sourceRefOverride}
                    onChange={(ev) => setSourceRefOverride(ev.target.value)}
                    placeholder={app.source_ref}
                    disabled={actionsDisabled}
                    className="ui-input py-1.5 font-mono text-xs"
                  />
                </div>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2 border-t border-hairline pt-4">
              <button
                type="button"
                disabled={actionsDisabled}
                onClick={() =>
                  void runLifecycle("Deploy", () => {
                    const ref = sourceRefOverride.trim();
                    return deploymentsApi.deploy(
                      app.app_id,
                      app.source_type === "git" && ref ? { source_ref: ref } : undefined,
                    );
                  })
                }
                className="ui-btn-primary"
              >
                <UploadCloud className="h-3.5 w-3.5" strokeWidth={1.75} />
                Deploy
              </button>

              <button
                type="button"
                disabled={actionsDisabled}
                onClick={() => void runLifecycle("Start", () => deploymentsApi.start(app.app_id))}
                className="ui-btn-secondary"
              >
                <Play className="h-3.5 w-3.5 text-[var(--status-healthy)]" strokeWidth={1.75} />
                Start
              </button>

              <button
                type="button"
                disabled={actionsDisabled}
                onClick={() => setStopOpen(true)}
                className="ui-btn-secondary"
              >
                <Square className="h-3.5 w-3.5 text-[var(--status-warning)]" strokeWidth={1.75} />
                Stop
              </button>

              <button
                type="button"
                disabled={actionsDisabled}
                onClick={() => void runLifecycle("Restart", () => deploymentsApi.restart(app.app_id))}
                className="ui-btn-secondary"
              >
                <RotateCw className="h-3.5 w-3.5" strokeWidth={1.75} />
                Restart
              </button>
            </div>
          </div>
        </section>
      </div>

      <section className="ui-panel overflow-hidden border-l-2 border-l-[var(--status-critical)] text-xs">
        <div className="border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-[var(--status-critical-text)]">Danger Zone</h2>
        </div>
        <div className="divide-y divide-hairline">
          <div className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="text-xs font-medium text-ink">Unregister Application</div>
              <p className="mt-0.5 text-[11px] text-ink-secondary">
                Soft-removes registration and disables ingress. Docker volumes and encrypted SOPS
                secrets are preserved.
              </p>
            </div>
            <button
              type="button"
              disabled={actionsDisabled}
              onClick={() => setUnregisterOpen(true)}
              className="ui-btn-danger shrink-0"
            >
              Unregister
            </button>
          </div>

          <div className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="text-xs font-medium text-[var(--status-critical-text)]">Purge Application</div>
              <p className="mt-0.5 text-[11px] text-ink-secondary">
                Permanently destroys labeled containers, networks, and volumes. Optionally removes
                images, project checkout, and encrypted secrets.
              </p>
            </div>
            <button
              type="button"
              disabled={actionsDisabled}
              onClick={() => {
                setConfirmAppId("");
                setConfirmDestroyVolumes(false);
                setRemoveImages(false);
                setRemoveProjectDir(false);
                setRemoveSecrets(false);
                setPurgeReason("");
                setPurgeOpen(true);
              }}
              className="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-md bg-[var(--status-critical)] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626] disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Trash2 className="h-3.5 w-3.5" strokeWidth={1.75} />
              Purge
            </button>
          </div>
        </div>
      </section>

      <Modal
        open={stopOpen}
        onClose={() => setStopOpen(false)}
        title={`Stop ${app.app_id}?`}
        subtitle="Stops running containers without destroying persistent data."
      >
        <p className="text-xs leading-relaxed text-ink-secondary">
          Stopping <span className="font-mono text-ink">{app.app_id}</span> removes its running
          containers and detaches its ingress route snippet. Named Docker volumes and encrypted
          secrets are strictly preserved.
        </p>
        <div className="mt-5 flex justify-end gap-2 border-t border-hairline pt-3.5">
          <button type="button" onClick={() => setStopOpen(false)} className="ui-btn-secondary">
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void handleStopConfirm()}
            className="inline-flex items-center justify-center rounded-md bg-[var(--status-warning)] px-3.5 py-1.5 text-xs font-medium text-[#0c0d0f] transition-colors hover:bg-[#ca8a04]"
          >
            Confirm stop
          </button>
        </div>
      </Modal>

      <Modal
        open={unregisterOpen}
        onClose={() => setUnregisterOpen(false)}
        title={`Unregister ${app.app_id}?`}
        subtitle="Non-destructive soft removal."
      >
        <p className="text-xs leading-relaxed text-ink-secondary">
          Registration for <span className="font-mono text-ink">{app.app_id}</span> will be
          soft-removed and its ingress route disabled.{" "}
          <strong className="font-medium text-ink">
            Docker volumes AND encrypted SOPS secrets are preserved
          </strong>{" "}
          and can be reused if the slug is re-registered later.
        </p>
        <div className="mt-5 flex justify-end gap-2 border-t border-hairline pt-3.5">
          <button
            type="button"
            onClick={() => setUnregisterOpen(false)}
            className="ui-btn-secondary"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void handleUnregisterConfirm()}
            className="inline-flex items-center justify-center rounded-md bg-[var(--status-critical)] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626]"
          >
            Confirm unregister
          </button>
        </div>
      </Modal>

      <Modal
        open={purgeOpen}
        onClose={() => setPurgeOpen(false)}
        title={`Purge ${app.app_id}`}
        subtitle="Irreversible destructive operation."
      >
        <form onSubmit={(ev) => void handlePurgeSubmit(ev)} className="space-y-4 text-xs">
          <div>
            <label htmlFor="purge-confirm-id" className="ui-label">
              Type <span className="font-mono text-[var(--status-critical-text)]">{app.app_id}</span> to confirm
            </label>
            <input
              id="purge-confirm-id"
              type="text"
              required
              value={confirmAppId}
              onChange={(ev) => setConfirmAppId(ev.target.value)}
              className="ui-input py-1.5 font-mono text-xs"
            />
          </div>

          <label className="flex items-start gap-2 text-[var(--status-critical-text)]">
            <input
              type="checkbox"
              checked={confirmDestroyVolumes}
              onChange={(ev) => setConfirmDestroyVolumes(ev.target.checked)}
              className="mt-0.5 rounded border-strong bg-canvas"
            />
            <span>I understand this will permanently destroy all labeled Docker volumes.</span>
          </label>

          <div className="space-y-2 rounded-md border border-hairline bg-canvas p-3">
            <label className="flex items-center gap-2 text-ink-secondary">
              <input
                type="checkbox"
                checked={removeImages}
                onChange={(ev) => setRemoveImages(ev.target.checked)}
              />
              <span>Remove local images (lovshik-hub/{app.app_id}/*)</span>
            </label>
            <label className="flex items-center gap-2 text-ink-secondary">
              <input
                type="checkbox"
                checked={removeProjectDir}
                onChange={(ev) => setRemoveProjectDir(ev.target.checked)}
              />
              <span>Remove checked-out project directory</span>
            </label>
            <label className="flex items-start gap-2 text-[var(--status-warning-text)]">
              <input
                type="checkbox"
                checked={removeSecrets}
                onChange={(ev) => setRemoveSecrets(ev.target.checked)}
                className="mt-0.5"
              />
              <span>
                Permanently delete encrypted SOPS secrets file (
                <span className="font-mono">{app.app_id}.enc.yaml</span>)
              </span>
            </label>
          </div>

          <div>
            <label htmlFor="purge-reason" className="ui-label">
              Reason (required)
            </label>
            <input
              id="purge-reason"
              type="text"
              required
              value={purgeReason}
              onChange={(ev) => setPurgeReason(ev.target.value)}
              placeholder="Decommission environment"
              className="ui-input py-1.5 text-xs"
            />
          </div>

          <div className="flex justify-end gap-2 border-t border-hairline pt-3.5">
            <button type="button" onClick={() => setPurgeOpen(false)} className="ui-btn-secondary">
              Cancel
            </button>
            <button
              type="submit"
              disabled={!canPurgeSubmit || busyAction === "Purge"}
              className="inline-flex items-center justify-center rounded-md bg-[var(--status-critical)] px-4 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#dc2626] disabled:cursor-not-allowed disabled:opacity-40"
            >
              Permanently purge
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
