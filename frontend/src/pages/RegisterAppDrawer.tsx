import { useMemo, useState, type FormEvent } from "react";
import { HubProblemError } from "../api/client";
import { appsApi } from "../api/endpoints";
import type { AppDetail } from "../api/types";
import { Banner } from "../components/Banner";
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

  const fieldIssues = useMemo(() => {
    if (!(error instanceof HubProblemError) || !error.errors?.length) {
      return { manifest: [] as string[], compose: [] as string[], hasOther: false };
    }
    const manifest: string[] = [];
    const compose: string[] = [];
    let hasOther = false;
    for (const item of error.errors) {
      if (item.field === "manifest_yaml" || item.field.startsWith("manifest")) {
        manifest.push(item.issue);
      } else if (item.field === "compose_yaml" || item.field.startsWith("compose")) {
        compose.push(item.issue);
      } else {
        hasOther = true;
      }
    }
    return { manifest, compose, hasOther };
  }, [error]);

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
      <div className="mb-4">
        <Banner tone="info">
          Registration validates the manifest and Compose file statically. It never
          automatically builds, deploys, or exposes the application on ingress.
        </Banner>
      </div>

      <form onSubmit={(ev) => void handleSubmit(ev)} className="space-y-4">
        {error != null && (
          <ProblemAlert
            error={error}
            hideFieldErrors={
              !fieldIssues.hasOther &&
              (fieldIssues.manifest.length > 0 || fieldIssues.compose.length > 0)
            }
          />
        )}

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
            aria-invalid={fieldIssues.manifest.length > 0}
            aria-describedby={fieldIssues.manifest.length > 0 ? "reg-manifest-error" : undefined}
            className="ui-input p-3 font-mono text-xs leading-relaxed"
          />
          {fieldIssues.manifest.length > 0 && (
            <p id="reg-manifest-error" className="mt-1 text-[11px] text-[var(--status-critical-text)]">
              {fieldIssues.manifest.join(" · ")}
            </p>
          )}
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
            aria-invalid={fieldIssues.compose.length > 0}
            aria-describedby={fieldIssues.compose.length > 0 ? "reg-compose-error" : undefined}
            className="ui-input p-3 font-mono text-xs leading-relaxed"
          />
          {fieldIssues.compose.length > 0 && (
            <p id="reg-compose-error" className="mt-1 text-[11px] text-[var(--status-critical-text)]">
              {fieldIssues.compose.join(" · ")}
            </p>
          )}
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
