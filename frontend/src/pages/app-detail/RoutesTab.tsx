import { useEffect, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Globe, Info } from "lucide-react";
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
    <div className="space-y-6">
      <div className="flex items-start gap-2.5 rounded-lg border border-sky-500/30 bg-sky-950/30 p-3 text-xs text-sky-200">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-sky-400" />
        <p>
          Enabling ingress requires the application to be in{" "}
          <span className="font-mono">running_healthy</span> state. Routes are managed via Caddy
          with atomic validation and reload.
        </p>
      </div>

      {routeQuery.error != null && <ProblemAlert error={routeQuery.error} />}
      {error != null && <ProblemAlert error={error} />}
      {savedNotice && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-4 py-2.5 text-xs text-emerald-200">
          {savedNotice}
        </div>
      )}

      {route && (
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
              <Globe className="h-4 w-4 text-sky-400" />
              Current Route State
            </h2>
            <StateBadge value={route.sync_status} />
          </div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <div className="text-[11px] text-slate-500">Hostname</div>
              <div className="mt-1 font-mono text-slate-100">{route.hostname}</div>
            </div>
            <div>
              <div className="text-[11px] text-slate-500">Upstream</div>
              <div className="mt-1 font-mono text-slate-200 tabular-nums">
                {route.upstream_host}:{route.internal_port}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-slate-500">TLS Mode</div>
              <div className="mt-1 font-mono text-slate-200">{route.tls_mode}</div>
            </div>
            <div>
              <div className="text-[11px] text-slate-500">Enabled</div>
              <div className="mt-1 text-slate-200">{route.enabled ? "Yes" : "No"}</div>
            </div>
            <div>
              <div className="text-[11px] text-slate-500">Last Synced</div>
              <div className="mt-1 text-slate-300 tabular-nums">
                {formatTs(route.last_synced_at)}
              </div>
            </div>
            <div>
              <div className="text-[11px] text-slate-500">Last Error</div>
              <div className="mt-1 text-rose-300">{route.last_error ?? "—"}</div>
            </div>
          </div>
        </section>
      )}

      <form
        onSubmit={(ev) => void handleSubmit(ev)}
        className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-xs"
      >
        <h2 className="text-sm font-semibold text-slate-100">Update Ingress Route</h2>

        <label className="flex items-center gap-2.5 text-slate-200">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(ev) => setEnabled(ev.target.checked)}
          />
          <span>Enable Caddy ingress routing</span>
        </label>

        <div className="max-w-sm">
          <label htmlFor="route-subdomain" className="mb-1 block font-medium text-slate-300">
            Subdomain label
          </label>
          <input
            id="route-subdomain"
            type="text"
            value={subdomain}
            onChange={(ev) => setSubdomain(ev.target.value)}
            placeholder={app.app_id}
            className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-slate-100"
          />
          <p className="mt-1 text-[11px] text-slate-500">
            Lowercase DNS label (1–63 chars). Reserved labels (hub, caddy, admin, api) are blocked.
          </p>
        </div>

        <div className="pt-1">
          <button
            type="submit"
            disabled={saving}
            className="rounded-md bg-sky-500 px-4 py-2 font-medium text-slate-950 transition hover:bg-sky-400 disabled:opacity-50"
          >
            {saving ? "Saving route…" : "Save route"}
          </button>
        </div>
      </form>
    </div>
  );
}
