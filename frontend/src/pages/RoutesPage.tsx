import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Globe, RefreshCw } from "lucide-react";
import { routesApi } from "../api/endpoints";
import type { RouteItem, RoutesSyncResponse } from "../api/types";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { PageHeader } from "../components/PageHeader";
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
    <div className="space-y-5">
      <PageHeader
        title="Ingress Routes"
        description="Authoritative Caddy reverse-proxy route records managed by Lovshik Hub."
        actions={
          <button
            type="button"
            onClick={() => void handleSync()}
            disabled={syncing}
            className="ui-btn-secondary"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} strokeWidth={1.75} />
            {syncing ? "Reconciling…" : "Reconcile Routes"}
          </button>
        }
      />

      {syncError != null && <ProblemAlert error={syncError} />}
      {syncResult != null && (
        <div
          role="status"
          className="rounded-md border border-hairline border-l-2 border-l-[var(--status-healthy)] bg-subtle px-3.5 py-2.5 text-xs text-ink tabular-nums"
        >
          Reconciliation complete: {syncResult.synced_count} synced, {syncResult.error_count} error
          {syncResult.error_count === 1 ? "" : "s"}.
        </div>
      )}
      {query.error != null && <ProblemAlert error={query.error} />}

      {query.isLoading ? (
        <div className="py-12 text-center text-xs text-ink-secondary">Loading routes…</div>
      ) : routes.length === 0 ? (
        <EmptyState
          icon={<Globe className="h-5 w-5" strokeWidth={1.5} />}
          title="No ingress routes configured"
          description="Routes are created lazily when ingress is enabled for an application."
        />
      ) : (
        <div className="ui-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th className="ui-th">Hostname</th>
                  <th className="ui-th">App</th>
                  <th className="ui-th">Upstream</th>
                  <th className="ui-th">Enabled</th>
                  <th className="ui-th">Sync Status</th>
                  <th className="ui-th">Last Synced</th>
                  <th className="ui-th">Last Error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {routes.map((route) => (
                  <tr key={route.id} className="transition-colors hover:bg-subtle">
                    <td className="ui-td ui-mono-id text-ink">{route.hostname}</td>
                    <td className="ui-td">
                      <Link
                        to={`/apps/${encodeURIComponent(route.app_id)}`}
                        className="ui-mono-id text-[var(--status-info-text)] transition-colors hover:text-ink"
                      >
                        {route.app_id}
                      </Link>
                    </td>
                    <td className="ui-td ui-mono-id text-ink-secondary">
                      {route.upstream_host}:{route.internal_port}
                    </td>
                    <td className="ui-td">
                      {route.enabled ? (
                        <span className="text-[var(--status-healthy-text)]">Yes</span>
                      ) : (
                        <span className="text-ink-muted">No</span>
                      )}
                    </td>
                    <td className="ui-td">
                      <StateBadge value={route.sync_status} />
                    </td>
                    <td className="ui-td text-ink-secondary tabular-nums">
                      {formatTs(route.last_synced_at)}
                    </td>
                    <td
                      className="ui-td max-w-xs truncate text-[var(--status-critical-text)]"
                      title={route.last_error ?? ""}
                    >
                      {route.last_error ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="border-t border-hairline">
            <CursorLoadMore
              hasMore={Boolean(query.hasNextPage)}
              loading={query.isFetchingNextPage}
              onLoadMore={() => void query.fetchNextPage()}
              loadedCount={routes.length}
            />
          </div>
        </div>
      )}
    </div>
  );
}
