import { useEffect, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Info } from "lucide-react";
import { routesApi } from "../../api/endpoints";
import type { AppDetail, RouteItem } from "../../api/types";
import { ProblemAlert } from "../../components/ProblemAlert";
import { StateBadge } from "../../components/StateBadge";

function formatTs(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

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
      <div className="flex items-start gap-2.5 rounded-md border border-hairline border-l-2 border-l-[var(--status-info)] bg-subtle px-3.5 py-2.5 text-xs text-ink-secondary">
        <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[var(--status-info)]" strokeWidth={1.75} />
        <p>
          Enabling ingress requires the application to be in{" "}
          <span className="font-mono text-ink">running_healthy</span> state. Routes are managed via
          Caddy with atomic validation and reload.
        </p>
      </div>

      {routeQuery.error != null && <ProblemAlert error={routeQuery.error} />}
      {error != null && <ProblemAlert error={error} />}
      {savedNotice && (
        <div
          role="status"
          className="rounded-md border border-hairline border-l-2 border-l-[var(--status-healthy)] bg-subtle px-3.5 py-2.5 text-xs text-ink"
        >
          {savedNotice}
        </div>
      )}

      {route && (
        <section className="ui-panel overflow-hidden text-xs">
          <div className="flex items-center justify-between border-b border-hairline bg-subtle px-4 py-2.5">
            <h2 className="text-xs font-semibold text-ink">Current Route State</h2>
            <StateBadge value={route.sync_status} />
          </div>
          <table className="w-full text-left text-xs">
            <tbody className="divide-y divide-hairline">
              <tr>
                <th className="w-36 px-4 py-2.5 font-normal text-ink-muted">Hostname</th>
                <td className="px-4 py-2.5 font-mono text-[11px] text-ink">{route.hostname}</td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Upstream</th>
                <td className="px-4 py-2.5 font-mono text-[11px] text-ink-secondary tabular-nums">
                  {route.upstream_host}:{route.internal_port}
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">TLS Mode</th>
                <td className="px-4 py-2.5 font-mono text-[11px] text-ink-secondary">
                  {route.tls_mode}
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Enabled</th>
                <td className="px-4 py-2.5 text-ink">
                  {route.enabled ? (
                    <span className="text-[var(--status-healthy-text)]">Yes</span>
                  ) : (
                    <span className="text-ink-muted">No</span>
                  )}
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Last Synced</th>
                <td className="px-4 py-2.5 text-ink-secondary tabular-nums">
                  {formatTs(route.last_synced_at)}
                </td>
              </tr>
              <tr>
                <th className="px-4 py-2.5 font-normal text-ink-muted">Last Error</th>
                <td className="px-4 py-2.5 text-[var(--status-critical-text)]">{route.last_error ?? "—"}</td>
              </tr>
            </tbody>
          </table>
        </section>
      )}

      <form onSubmit={(ev) => void handleSubmit(ev)} className="ui-panel overflow-hidden text-xs">
        <div className="border-b border-hairline bg-subtle px-4 py-2.5">
          <h2 className="text-xs font-semibold text-ink">Update Ingress Route</h2>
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
