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
      <div className="mb-4 flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-info)] bg-subtle p-3 text-xs text-ink-secondary">
        <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-info)]" strokeWidth={1.75} />
        <p className="leading-relaxed">
          Registration validates the manifest and Compose file statically. It never
          automatically builds, deploys, or exposes the application on ingress.
        </p>
      </div>

      <form onSubmit={(ev) => void handleSubmit(ev)} className="space-y-4">
        {error != null && <ProblemAlert error={error} />}

        <div>
          <label htmlFor="reg-manifest" className="ui-label">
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
            className="ui-input p-3 font-mono text-xs leading-relaxed"
          />
        </div>

        <div>
          <label htmlFor="reg-compose" className="ui-label">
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
            className="ui-input p-3 font-mono text-xs leading-relaxed"
          />
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-hairline pt-4">
          <button type="button" onClick={onClose} className="ui-btn-secondary">
            Cancel
          </button>
          <button type="submit" disabled={submitting} className="ui-btn-primary">
            {submitting ? "Validating…" : "Register app"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
