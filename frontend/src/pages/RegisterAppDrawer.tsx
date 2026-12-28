import { useState, type FormEvent } from "react";
import { Info } from "lucide-react";
import { appsApi } from "../api/endpoints";
import type { AppDetail } from "../api/types";
import { Modal } from "../components/Modal";
import { ProblemAlert } from "../components/ProblemAlert";

const MANIFEST_PLACEHOLDER = `schema_version: "1.0"
app:
  id: my-app
  name: My App
  source:
    type: git
    repository_url: https://github.com/example/my-app.git
    default_ref: main
runtime:
  compose_file: compose.yaml
  entrypoint_service: web
  internal_port: 8000
healthcheck:
  path: /health
  interval_seconds: 15
  timeout_seconds: 5
  retries: 3
  start_period_seconds: 10`;

const COMPOSE_PLACEHOLDER = `services:
  web:
    build: .
    restart: unless-stopped`;

export function RegisterAppDrawer({
  open,
  onClose,
  onRegistered,
}: {
  open: boolean;
  onClose: () => void;
  onRegistered: (app: AppDetail) => void;
}) {
  const [manifestYaml, setManifestYaml] = useState("");
  const [composeYaml, setComposeYaml] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function handleSubmit(ev: FormEvent) {
    ev.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const created = await appsApi.register({
        manifest_yaml: manifestYaml,
        compose_yaml: composeYaml,
      });
      setManifestYaml("");
      setComposeYaml("");
      onRegistered(created);
      onClose();
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Register Application"
      subtitle="Validate and register hub-app.yaml alongside compose.yaml."
      drawer
    >
      <div className="mb-4 flex items-start gap-2.5 rounded-lg border border-sky-500/30 bg-sky-950/30 p-3 text-xs text-sky-200">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
        <p>
          Registration validates the manifest and Compose file statically. It never
          automatically builds, deploys, or exposes the application on ingress.
        </p>
      </div>

      <form onSubmit={(ev) => void handleSubmit(ev)} className="space-y-4">
        {error != null && <ProblemAlert error={error} />}

        <div>
          <label htmlFor="reg-manifest" className="mb-1.5 block text-xs font-medium text-slate-300">
            hub-app.yaml
          </label>
          <textarea
            id="reg-manifest"
            required
            rows={12}
            value={manifestYaml}
            onChange={(ev) => setManifestYaml(ev.target.value)}
            placeholder={MANIFEST_PLACEHOLDER}
            spellCheck={false}
            className="w-full rounded-md border border-slate-700 bg-slate-950 p-3 font-mono text-xs text-slate-100 placeholder-slate-600 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
          />
        </div>

        <div>
          <label htmlFor="reg-compose" className="mb-1.5 block text-xs font-medium text-slate-300">
            compose.yaml
          </label>
          <textarea
            id="reg-compose"
            required
            rows={8}
            value={composeYaml}
            onChange={(ev) => setComposeYaml(ev.target.value)}
            placeholder={COMPOSE_PLACEHOLDER}
            spellCheck={false}
            className="w-full rounded-md border border-slate-700 bg-slate-950 p-3 font-mono text-xs text-slate-100 placeholder-slate-600 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
          />
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-slate-800 pt-4">
          <button
            type="button"
            onClick={onClose}
            className="rounded-md border border-slate-700 px-3.5 py-2 text-xs font-medium text-slate-300 transition hover:bg-slate-800"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={submitting}
            className="rounded-md bg-sky-500 px-4 py-2 text-xs font-medium text-slate-950 transition hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {submitting ? "Validating…" : "Register app"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
