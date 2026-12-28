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
    <div className="space-y-6">
      {error != null && <ProblemAlert error={error} />}
      {notice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-4 py-2.5 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <h2 className="mb-4 text-sm font-semibold text-slate-100">Application Metadata</h2>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Source URL
            </div>
            <div className="mt-1 break-all font-mono text-xs text-slate-200">{app.source_url}</div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Source Ref
            </div>
            <div className="mt-1 font-mono text-xs text-slate-200">{app.source_ref}</div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Ingress Subdomain
            </div>
            <div className="mt-1 font-mono text-xs text-slate-200">
              {app.subdomain ?? "Not set"} ({app.routing_enabled ? "enabled" : "disabled"})
            </div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Created
            </div>
            <div className="mt-1 text-xs text-slate-300 tabular-nums">
              {formatTs(app.created_at)}
            </div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Updated
            </div>
            <div className="mt-1 text-xs text-slate-300 tabular-nums">
              {formatTs(app.updated_at)}
            </div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Description
            </div>
            <div className="mt-1 text-xs text-slate-300">
              {app.description ?? "No description provided."}
            </div>
          </div>
        </div>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <h2 className="text-sm font-semibold text-slate-100">Lifecycle Controls</h2>
        <p className="mt-0.5 text-xs text-slate-400">
          Explicit operator actions routed through the restricted execution agent.
        </p>

        <div className="mt-4 flex flex-wrap items-end gap-3">
          {app.source_type === "git" && (
            <div className="min-w-[200px] flex-1 max-w-xs">
              <label
                htmlFor="deploy-source-ref"
                className="mb-1 block text-[11px] font-medium text-slate-400"
              >
                Optional source_ref override
              </label>
              <input
                id="deploy-source-ref"
                type="text"
                value={sourceRefOverride}
                onChange={(ev) => setSourceRefOverride(ev.target.value)}
                placeholder={app.source_ref}
                disabled={actionsDisabled}
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 placeholder-slate-600 disabled:opacity-50"
              />
            </div>
          )}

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
            className="inline-flex items-center gap-1.5 rounded-md bg-sky-500 px-3.5 py-2 text-xs font-medium text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <UploadCloud className="h-3.5 w-3.5" />
            Deploy
          </button>

          <button
            type="button"
            disabled={actionsDisabled}
            onClick={() => void runLifecycle("Start", () => deploymentsApi.start(app.app_id))}
            className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/40 bg-emerald-950/30 px-3.5 py-2 text-xs font-medium text-emerald-200 transition hover:bg-emerald-900/40 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5" />
            Start
          </button>

          <button
            type="button"
            disabled={actionsDisabled}
            onClick={() => setStopOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/40 bg-amber-950/30 px-3.5 py-2 text-xs font-medium text-amber-200 transition hover:bg-amber-900/40 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Square className="h-3.5 w-3.5" />
            Stop
          </button>

          <button
            type="button"
            disabled={actionsDisabled}
            onClick={() => void runLifecycle("Restart", () => deploymentsApi.restart(app.app_id))}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <RotateCw className="h-3.5 w-3.5" />
            Restart
          </button>
        </div>
      </section>

      <section className="rounded-xl border border-rose-500/30 bg-rose-950/20 p-5">
        <h2 className="text-sm font-semibold text-rose-200">Danger Zone</h2>
        <div className="mt-4 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="text-xs font-medium text-slate-200">Unregister Application</div>
            <p className="text-[11px] text-slate-400">
              Soft-removes registration and disables ingress. Docker volumes and encrypted SOPS
              secrets are preserved.
            </p>
          </div>
          <button
            type="button"
            disabled={actionsDisabled}
            onClick={() => setUnregisterOpen(true)}
            className="shrink-0 rounded-md border border-rose-500/40 px-3.5 py-1.5 text-xs font-medium text-rose-200 transition hover:bg-rose-900/40 disabled:opacity-50"
          >
            Unregister
          </button>
        </div>

        <div className="mt-4 flex flex-col gap-4 border-t border-rose-500/20 pt-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="text-xs font-medium text-rose-200">Purge Application</div>
            <p className="text-[11px] text-slate-400">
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
            className="inline-flex shrink-0 items-center gap-1.5 rounded-md bg-rose-600 px-3.5 py-1.5 text-xs font-medium text-white transition hover:bg-rose-500 disabled:opacity-50"
          >
            <Trash2 className="h-3.5 w-3.5" />
            Purge
          </button>
        </div>
      </section>

      <Modal
        open={stopOpen}
        onClose={() => setStopOpen(false)}
        title={`Stop ${app.app_id}?`}
        subtitle="Stops running containers without destroying persistent data."
      >
        <p className="text-xs text-slate-300">
          Stopping <span className="font-mono">{app.app_id}</span> removes its running containers
          and detaches its ingress route snippet. Named Docker volumes and encrypted secrets are
          strictly preserved.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => setStopOpen(false)}
            className="rounded-md border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void handleStopConfirm()}
            className="rounded-md bg-amber-500 px-3.5 py-1.5 text-xs font-medium text-slate-950 hover:bg-amber-400"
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
        <p className="text-xs text-slate-300">
          Registration for <span className="font-mono">{app.app_id}</span> will be soft-removed and
          its ingress route disabled. <strong>Docker volumes AND encrypted SOPS secrets are
          preserved</strong> and can be reused if the slug is re-registered later.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => setUnregisterOpen(false)}
            className="rounded-md border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void handleUnregisterConfirm()}
            className="rounded-md bg-rose-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-rose-500"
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
            <label htmlFor="purge-confirm-id" className="mb-1 block font-medium text-slate-300">
              Type <span className="font-mono text-rose-300">{app.app_id}</span> to confirm
            </label>
            <input
              id="purge-confirm-id"
              type="text"
              required
              value={confirmAppId}
              onChange={(ev) => setConfirmAppId(ev.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
            />
          </div>

          <label className="flex items-start gap-2 text-rose-200">
            <input
              type="checkbox"
              checked={confirmDestroyVolumes}
              onChange={(ev) => setConfirmDestroyVolumes(ev.target.checked)}
              className="mt-0.5 rounded border-slate-600"
            />
            <span>I understand this will permanently destroy all labeled Docker volumes.</span>
          </label>

          <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
            <label className="flex items-center gap-2 text-slate-300">
              <input
                type="checkbox"
                checked={removeImages}
                onChange={(ev) => setRemoveImages(ev.target.checked)}
              />
              <span>Remove local images (lovshik-hub/{app.app_id}/*)</span>
            </label>
            <label className="flex items-center gap-2 text-slate-300">
              <input
                type="checkbox"
                checked={removeProjectDir}
                onChange={(ev) => setRemoveProjectDir(ev.target.checked)}
              />
              <span>Remove checked-out project directory</span>
            </label>
            <label className="flex items-start gap-2 text-amber-200">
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
            <label htmlFor="purge-reason" className="mb-1 block font-medium text-slate-300">
              Reason (required)
            </label>
            <input
              id="purge-reason"
              type="text"
              required
              value={purgeReason}
              onChange={(ev) => setPurgeReason(ev.target.value)}
              placeholder="Decommission environment"
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-slate-100"
            />
          </div>

          <div className="flex justify-end gap-2 border-t border-slate-800 pt-3">
            <button
              type="button"
              onClick={() => setPurgeOpen(false)}
              className="rounded-md border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={!canPurgeSubmit || busyAction === "Purge"}
              className="rounded-md bg-rose-600 px-4 py-1.5 font-medium text-white hover:bg-rose-500 disabled:cursor-not-allowed disabled:opacity-40"
            >
              Permanently purge
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
