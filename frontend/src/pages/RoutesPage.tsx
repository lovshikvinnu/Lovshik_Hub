import { Fragment, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, Globe, RefreshCw, Search } from "lucide-react";
import { routesApi } from "../api/endpoints";
import type { RouteItem, RoutesSyncResponse } from "../api/types";
import { Banner } from "../components/Banner";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { PageHeader } from "../components/PageHeader";
import { ProblemAlert } from "../components/ProblemAlert";
import { SkeletonRows } from "../components/Skeleton";
import { StateBadge } from "../components/StateBadge";
import { formatTimestamp } from "../lib/format";

export function RoutesPage() {
  const queryClient = useQueryClient();
  const [syncing, setSyncing] = useState(false);
  const [syncResult, setSyncResult] = useState<RoutesSyncResponse | null>(null);
  const [syncError, setSyncError] = useState<unknown>(null);
  const [search, setSearch] = useState("");
  const [enabledFilter, setEnabledFilter] = useState<"all" | "enabled" | "disabled">("all");
  const [expandedErrorId, setExpandedErrorId] = useState<string | null>(null);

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

  const filteredRoutes = useMemo(() => {
    const q = search.trim().toLowerCase();
    return routes.filter((route) => {
      if (enabledFilter === "enabled" && !route.enabled) return false;
      if (enabledFilter === "disabled" && route.enabled) return false;
      if (!q) return true;
      return (
        route.hostname.toLowerCase().includes(q) ||
        route.app_id.toLowerCase().includes(q) ||
        route.upstream_host.toLowerCase().includes(q)
      );
    });
  }, [routes, search, enabledFilter]);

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
            <RefreshCw
              className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`}
              strokeWidth={1.75}
              aria-hidden="true"
            />
            {syncing ? "Reconciling…" : "Reconcile Routes"}
          </button>
        }
      />

      {syncError != null && <ProblemAlert error={syncError} />}
      {syncResult != null && (
        <Banner
          tone={syncResult.error_count > 0 ? "warning" : "healthy"}
          onDismiss={() => setSyncResult(null)}
        >
          <span className="tabular-nums">
            Reconciliation complete: {syncResult.synced_count} synced, {syncResult.error_count}{" "}
            error{syncResult.error_count === 1 ? "" : "s"}.
          </span>
        </Banner>
      )}
      {query.error != null && <ProblemAlert error={query.error} />}

      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative min-w-[220px] flex-1">
            <Search
              className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-ink-muted"
              strokeWidth={1.75}
              aria-hidden="true"
            />
            <input
              type="search"
              aria-label="Filter routes"
              value={search}
              onChange={(ev) => setSearch(ev.target.value)}
              placeholder="Filter loaded routes by hostname or app ID…"
              className="ui-input py-1.5 pl-8 text-xs"
            />
          </div>
          <select
            aria-label="Filter by enabled state"
            value={enabledFilter}
            onChange={(ev) =>
              setEnabledFilter(ev.target.value as "all" | "enabled" | "disabled")
            }
            className="ui-input w-auto py-1.5 text-xs"
          >
            <option value="all">All routes</option>
            <option value="enabled">Enabled only</option>
            <option value="disabled">Disabled only</option>
          </select>
        </div>
        {query.hasNextPage && (
          <p className="text-[11px] text-[var(--status-warning-text)]">
            Client-side filters apply to loaded pages only.
          </p>
        )}
      </div>

      {query.isLoading ? (
        <div className="ui-panel overflow-hidden">
          <div className="border-b border-hairline bg-surface px-4 py-2.5 text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
            Loading routes
          </div>
          <SkeletonRows rows={4} columns={5} />
        </div>
      ) : routes.length === 0 ? (
        query.error != null ? null : (
          <EmptyState
            icon={<Globe className="h-5 w-5" strokeWidth={1.5} aria-hidden="true" />}
            title="No ingress routes configured"
            description="Routes are created lazily when ingress is enabled for an application."
          />
        )
      ) : (
        <div className="ui-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th scope="col" className="ui-th">Hostname</th>
                  <th scope="col" className="ui-th">App</th>
                  <th scope="col" className="ui-th">Upstream</th>
                  <th scope="col" className="ui-th hidden md:table-cell">TLS</th>
                  <th scope="col" className="ui-th">Enabled</th>
                  <th scope="col" className="ui-th">Sync Status</th>
                  <th scope="col" className="ui-th hidden md:table-cell">Last Synced</th>
                  <th scope="col" className="ui-th">Last Error</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {filteredRoutes.map((route) => {
                  const hasError = Boolean(route.last_error);
                  const isExpanded = expandedErrorId === route.id;
                  return (
                    <Fragment key={route.id}>
                      <tr className="transition-colors hover:bg-subtle">
                        <td className="ui-td ui-mono-id text-ink">{route.hostname}</td>
                        <td className="ui-td whitespace-nowrap">
                          <Link
                            to={`/apps/${encodeURIComponent(route.app_id)}`}
                            className="ui-mono-id text-[var(--status-info-text)] transition-colors hover:text-ink"
                          >
                            {route.app_id}
                          </Link>
                        </td>
                        <td className="ui-td ui-mono-id whitespace-nowrap text-ink-secondary">
                          {route.upstream_host}:{route.internal_port}
                        </td>
                        <td className="ui-td hidden whitespace-nowrap font-mono text-[11px] text-ink-secondary md:table-cell">
                          {route.tls_mode}
                        </td>
                        <td className="ui-td whitespace-nowrap">
                          {route.enabled ? (
                            <span className="text-[var(--status-healthy-text)]">Yes</span>
                          ) : (
                            <span className="text-ink-muted">No</span>
                          )}
                        </td>
                        <td className="ui-td whitespace-nowrap">
                          <StateBadge value={route.sync_status} />
                        </td>
                        <td className="ui-td hidden whitespace-nowrap text-ink-secondary tabular-nums md:table-cell">
                          {formatTimestamp(route.last_synced_at)}
                        </td>
                        <td className="ui-td max-w-[190px] overflow-hidden">
                          {hasError ? (
                            <button
                              type="button"
                              aria-expanded={isExpanded}
                              aria-label={
                                isExpanded
                                  ? `Hide error for ${route.hostname}`
                                  : `View error for ${route.hostname}`
                              }
                              onClick={() =>
                                setExpandedErrorId(isExpanded ? null : route.id)
                              }
                              className="inline-flex max-w-[170px] items-center gap-1 overflow-hidden text-left text-[var(--status-critical-text)] hover:text-ink"
                            >
                              {isExpanded ? (
                                <ChevronDown className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
                              ) : (
                                <ChevronRight className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} aria-hidden="true" />
                              )}
                              <span className="truncate">{route.last_error}</span>
                            </button>
                          ) : (
                            <span className="text-ink-muted">—</span>
                          )}
                        </td>
                      </tr>
                      {hasError && isExpanded && (
                        <tr className="bg-canvas">
                          <td colSpan={8} className="border-t border-hairline px-4 py-3">
                            <div className="mb-1 text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
                              Full Sync Error — {route.hostname}
                            </div>
                            <pre className="whitespace-pre-wrap break-words rounded-md border border-hairline bg-surface p-3 font-mono text-[11px] leading-relaxed text-[var(--status-critical-text)]">
                              {route.last_error}
                            </pre>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
          {filteredRoutes.length === 0 && (
            <div className="border-t border-hairline py-8 text-center text-xs text-ink-muted">
              No loaded routes match your filter.
            </div>
          )}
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
