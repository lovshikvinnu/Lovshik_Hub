import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Globe, RefreshCw } from "lucide-react";
import { routesApi } from "../api/endpoints";
import type { RouteItem, RoutesSyncResponse } from "../api/types";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { ProblemAlert } from "../components/ProblemAlert";
import { StateBadge } from "../components/StateBadge";

function formatTs(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function RoutesPage() {
  const queryClient = useQueryClient();
  const [syncing, setSyncing] = useState(false);
  const [syncResult, setSyncResult] = useState<RoutesSyncResponse | null>(null);
  const [syncError, setSyncError] = useState<unknown>(null);

  const query = useInfiniteQuery({
    queryKey: ["routes"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => routesApi.list({ limit: 50, cursor: pageParam }),
    getNextPageParam: (lastPage) =>
      lastPage.pagination.has_more ? lastPage.pagination.next_cursor : undefined,
  });

  const routes = useMemo<RouteItem[]>(
    () => query.data?.pages.flatMap((page) => page.items) ?? [],
    [query.data],
  );

  async function handleSync() {
    setSyncError(null);
    setSyncResult(null);
    setSyncing(true);
    try {
      const res = await routesApi.syncAll();
      setSyncResult(res);
      await queryClient.invalidateQueries({ queryKey: ["routes"] });
    } catch (err) {
      setSyncError(err);
    } finally {
      setSyncing(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-100">Ingress Routes</h1>
          <p className="text-xs text-slate-400">
            Authoritative Caddy reverse-proxy route records managed by Lovshik Hub.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void handleSync()}
          disabled={syncing}
          className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
          {syncing ? "Reconciling…" : "Reconcile Routes"}
        </button>
      </div>

      {syncError != null && <ProblemAlert error={syncError} />}
      {syncResult != null && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/30 px-4 py-2.5 text-xs text-emerald-200 tabular-nums">
          Reconciliation complete: {syncResult.synced_count} synced, {syncResult.error_count} error
          {syncResult.error_count === 1 ? "" : "s"}.
        </div>
      )}
      {query.error != null && <ProblemAlert error={query.error} />}

      {query.isLoading ? (
        <div className="py-12 text-center text-sm text-slate-400">Loading routes…</div>
      ) : routes.length === 0 ? (
        <EmptyState
          icon={<Globe className="h-5 w-5" />}
          title="No ingress routes configured"
          description="Routes are created lazily when ingress is enabled for an application."
        />
      ) : (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/50">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-3 font-medium">Hostname</th>
                  <th className="px-4 py-3 font-medium">App</th>
                  <th className="px-4 py-3 font-medium">Upstream</th>
                  <th className="px-4 py-3 font-medium">Enabled</th>
                  <th className="px-4 py-3 font-medium">Sync Status</th>
                  <th className="px-4 py-3 font-medium">Last Synced</th>
                  <th className="px-4 py-3 font-medium">Last Error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {routes.map((route) => (
                  <tr key={route.id} className="transition hover:bg-slate-800/30">
                    <td className="px-4 py-3 font-mono text-slate-100">{route.hostname}</td>
                    <td className="px-4 py-3">
                      <Link
                        to={`/apps/${encodeURIComponent(route.app_id)}`}
                        className="font-mono text-sky-300 hover:text-sky-200"
                      >
                        {route.app_id}
                      </Link>
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-300 tabular-nums">
                      {route.upstream_host}:{route.internal_port}
                    </td>
                    <td className="px-4 py-3">
                      {route.enabled ? (
                        <span className="text-emerald-300">Yes</span>
                      ) : (
                        <span className="text-slate-500">No</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <StateBadge value={route.sync_status} />
                    </td>
                    <td className="px-4 py-3 text-slate-400 tabular-nums">
                      {formatTs(route.last_synced_at)}
                    </td>
                    <td className="max-w-xs truncate px-4 py-3 text-rose-300/90" title={route.last_error ?? ""}>
                      {route.last_error ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <CursorLoadMore
            hasMore={Boolean(query.hasNextPage)}
            loading={query.isFetchingNextPage}
            onLoadMore={() => void query.fetchNextPage()}
            loadedCount={routes.length}
          />
        </div>
      )}
    </div>
  );
}
