import { useEffect, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { routesApi } from "../../api/endpoints";
import type { AppDetail, RouteItem } from "../../api/types";
import { Banner } from "../../components/Banner";
import { KeyValueTable } from "../../components/KeyValueTable";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";
import { formatTimestamp } from "../../lib/format";

async function findRouteForApp(appId: string): Promise<RouteItem | null> {
  let cursor: string | null = null;
  for (let i = 0; i < 10; i += 1) {
    const page = await routesApi.list({ limit: 200, cursor });
    const match = page.items.find((r) => r.app_id === appId);
    if (match) return match;
    if (!page.pagination.has_more || !page.pagination.next_cursor) break;
    cursor = page.pagination.next_cursor;
  }
  return null;
}

export function RoutesTab({ app }: { app: AppDetail }) {
  const queryClient = useQueryClient();
  const routeQuery = useQuery({
    queryKey: ["routes", "by-app", app.app_id],
    queryFn: () => findRouteForApp(app.app_id),
  });

  const route = routeQuery.data ?? null;
  const [enabled, setEnabled] = useState(app.routing_enabled);
  const [subdomain, setSubdomain] = useState(app.subdomain ?? app.app_id);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);

  useEffect(() => {
    if (route) {
      setEnabled(route.enabled);
      setSubdomain(route.subdomain);
    } else {
      setEnabled(app.routing_enabled);
      setSubdomain(app.subdomain ?? app.app_id);
    }
  }, [route, app.routing_enabled, app.subdomain, app.app_id]);

  async function handleSubmit(ev: FormEvent) {
    ev.preventDefault();
    setError(null);
    setSavedNotice(null);
    setSaving(true);
    try {
      const trimmed = subdomain.trim().toLowerCase();
      const currentSub = route?.subdomain ?? app.subdomain ?? "";
      const payload: { enabled: boolean; subdomain?: string } = { enabled };
      if (trimmed && trimmed !== currentSub) {
        payload.subdomain = trimmed;
      }
      const updated = await routesApi.updateForApp(app.app_id, payload);
      setSavedNotice(
        `Route updated: ${updated.hostname} (${updated.enabled ? "enabled" : "disabled"}, ${updated.sync_status}).`,
      );
      await queryClient.invalidateQueries({ queryKey: ["routes"] });
      await queryClient.invalidateQueries({ queryKey: ["app", app.app_id] });
      await queryClient.invalidateQueries({ queryKey: ["apps"] });
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-5">
      <Banner tone="info">
        Enabling ingress requires the application to be in{" "}
        <span className="font-mono text-ink">running_healthy</span> state. Routes are managed via
        Caddy with atomic validation and reload.
      </Banner>

      {routeQuery.error != null && <ProblemAlert error={routeQuery.error} />}
      {error != null && <ProblemAlert error={error} />}
      {savedNotice && (
        <Banner tone="healthy" role="status" onDismiss={() => setSavedNotice(null)}>
          {savedNotice}
        </Banner>
      )}

      {route && (
        <section className="ui-panel overflow-hidden text-xs">
          <div className="flex items-center justify-between border-b border-hairline bg-subtle px-4 py-2.5">
            <h2 className="text-[13px] font-semibold text-ink">Current Route State</h2>
            <StateBadge value={route.sync_status} />
          </div>
          <KeyValueTable
            labelWidthClass="w-36"
            rows={[
              { label: "Hostname", value: route.hostname, mono: true },
              {
                label: "Upstream",
                value: `${route.upstream_host}:${route.internal_port}`,
                mono: true,
              },
              { label: "TLS Mode", value: route.tls_mode, mono: true },
              {
                label: "Enabled",
                value: route.enabled ? (
                  <span className="text-[var(--status-healthy-text)]">Yes</span>
                ) : (
                  <span className="text-ink-muted">No</span>
                ),
              },
              { label: "Last Synced", value: formatTimestamp(route.last_synced_at), mono: true },
              {
                label: "Last Error",
                value: route.last_error ? (
                  <span className="text-[var(--status-critical-text)]">{route.last_error}</span>
                ) : (
                  "—"
                ),
              },
            ]}
          />
        </section>
      )}

      <form onSubmit={(ev) => void handleSubmit(ev)} className="ui-panel overflow-hidden text-xs">
        <div className="border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-[13px] font-semibold text-ink">Update Ingress Route</h2>
        </div>
        <div className="space-y-4 p-4">
          <label className="flex items-center gap-2.5 text-ink">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(ev) => setEnabled(ev.target.checked)}
            />
            <span>Enable Caddy ingress routing</span>
          </label>

          <div className="max-w-sm">
            <label htmlFor="route-subdomain" className="ui-label">
              Subdomain label
            </label>
            <input
              id="route-subdomain"
              type="text"
              value={subdomain}
              onChange={(ev) => setSubdomain(ev.target.value)}
              placeholder={app.app_id}
              className="ui-input py-1.5 font-mono text-xs"
            />
            <p className="mt-1 text-[11px] text-ink-muted">
              Lowercase DNS label (1–63 chars). Reserved labels (hub, caddy, admin, api) are
              blocked.
            </p>
          </div>

          <div className="border-t border-hairline pt-3.5">
            <button type="submit" disabled={saving} className="ui-btn-primary">
              {saving ? "Saving route…" : "Save route"}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}
