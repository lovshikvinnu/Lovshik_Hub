import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Boxes, Globe, Plus, Search } from "lucide-react";
import { appsApi } from "../api/endpoints";
import type { AppSummary } from "../api/types";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { PageHeader } from "../components/PageHeader";
import { ProblemAlert } from "../components/ProblemAlert";
import { SkeletonRows } from "../components/Skeleton";
import { StateBadge } from "../components/StateBadge";
import { formatTimestamp } from "../lib/format";
import { RegisterAppDrawer } from "./RegisterAppDrawer";

export function AppsOverviewPage() {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [stateFilter, setStateFilter] = useState("all");
  const [drawerOpen, setDrawerOpen] = useState(false);

  const query = useInfiniteQuery({
    queryKey: ["apps"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => appsApi.list({ limit: 50, cursor: pageParam }),
    getNextPageParam: (lastPage) =>
      lastPage.pagination.has_more ? lastPage.pagination.next_cursor : undefined,
  });

  const allApps = useMemo<AppSummary[]>(
    () => query.data?.pages.flatMap((page) => page.items) ?? [],
    [query.data],
  );

  const kpis = useMemo(() => {
    let runningHealthy = 0;
    let degradedOrFailed = 0;
    let stopped = 0;
    let routed = 0;
    for (const app of allApps) {
      if (app.actual_state === "running_healthy") runningHealthy += 1;
      if (app.actual_state === "degraded" || app.actual_state === "failed") {
        degradedOrFailed += 1;
      }
      if (app.actual_state === "stopped") stopped += 1;
      if (app.routing_enabled) routed += 1;
    }
    return {
      registered: allApps.length,
      runningHealthy,
      degradedOrFailed,
      stopped,
      routed,
    };
  }, [allApps]);

  const filteredApps = useMemo(() => {
    const q = search.trim().toLowerCase();
    return allApps.filter((app) => {
      if (stateFilter !== "all" && app.actual_state !== stateFilter) return false;
      if (!q) return true;
      return (
        app.app_id.toLowerCase().includes(q) ||
        app.name.toLowerCase().includes(q) ||
        (app.subdomain ?? "").toLowerCase().includes(q)
      );
    });
  }, [allApps, search, stateFilter]);

  return (
    <div className="space-y-5">
      <PageHeader
        title="Applications"
        description="Registered services managed by Lovshik Hub."
        actions={
          <button
            type="button"
            onClick={() => setDrawerOpen(true)}
            className="ui-btn-primary"
          >
            <Plus className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
            Register App
          </button>
        }
      />

      <section aria-label="Application summary metrics" className="space-y-1.5">
        <div className="ui-panel flex flex-wrap items-center gap-x-5 gap-y-2 px-4 py-2.5 text-xs">
          {[
            { label: "Registered", value: kpis.registered, dot: "bg-[var(--status-neutral)]" },
            { label: "Running Healthy", value: kpis.runningHealthy, dot: "bg-[var(--status-healthy)]" },
            { label: "Degraded / Failed", value: kpis.degradedOrFailed, dot: "bg-[var(--status-critical)]" },
            { label: "Stopped", value: kpis.stopped, dot: "bg-[var(--status-neutral)]" },
            { label: "Routed", value: kpis.routed, dot: "bg-[var(--status-info)]" },
          ].map((item) => (
            <div key={item.label} className="flex items-center gap-2 whitespace-nowrap">
              <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${item.dot}`} aria-hidden="true" />
              <span className="text-ink-secondary">{item.label}</span>
              <span className="font-mono text-xs font-medium text-ink tabular-nums">
                {item.value}
              </span>
            </div>
          ))}
        </div>
        {query.hasNextPage && (
          <p className="text-[11px] text-[var(--status-warning-text)]">
            Counts reflect loaded pages only. Load more to include remaining applications.
          </p>
        )}
      </section>

      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative min-w-[220px] flex-1">
          <Search
            className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-ink-muted"
            strokeWidth={1.75}
            aria-hidden="true"
          />
          <input
            type="search"
            value={search}
            onChange={(ev) => setSearch(ev.target.value)}
            placeholder="Filter by app ID, name, or subdomain…"
            className="ui-input py-1.5 pl-8 text-xs"
          />
        </div>
        <select
          aria-label="Filter by actual state"
          value={stateFilter}
          onChange={(ev) => setStateFilter(ev.target.value)}
          className="ui-input w-auto py-1.5 text-xs"
        >
          <option value="all">All states</option>
          <option value="registered">Registered</option>
          <option value="deploying">Deploying</option>
          <option value="running_healthy">Running healthy</option>
          <option value="degraded">Degraded</option>
          <option value="stopped">Stopped</option>
          <option value="failed">Failed</option>
        </select>
      </div>

      {query.error != null && <ProblemAlert error={query.error} />}

      {query.isLoading ? (
        <div className="ui-panel overflow-hidden">
          <div className="border-b border-hairline bg-surface px-4 py-2.5 text-[11px] font-medium uppercase tracking-[0.06em] text-ink-muted">
            Loading applications
          </div>
          <SkeletonRows rows={4} columns={5} />
        </div>
      ) : allApps.length === 0 ? (
        query.error != null ? null : (
          <EmptyState
            icon={<Boxes className="h-5 w-5" strokeWidth={1.5} aria-hidden="true" />}
            title="No applications registered"
            description="Register your first hub-app.yaml and compose.yaml pair to inspect and manage its lifecycle."
            action={
              <button
                type="button"
                onClick={() => setDrawerOpen(true)}
                className="ui-btn-primary"
              >
                Register App
              </button>
            }
          />
        )
      ) : (
        <div className="ui-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th scope="col" className="ui-th">Application</th>
                  <th scope="col" className="ui-th hidden md:table-cell">Source</th>
                  <th scope="col" className="ui-th">Desired</th>
                  <th scope="col" className="ui-th">Actual</th>
                  <th scope="col" className="ui-th">Ingress</th>
                  <th scope="col" className="ui-th hidden md:table-cell">Updated</th>
                  <th scope="col" className="ui-th text-right">Details</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {filteredApps.map((app) => (
                  <tr key={app.app_id} className="transition-colors hover:bg-subtle">
                    <td className="ui-td">
                      <Link
                        to={`/apps/${encodeURIComponent(app.app_id)}`}
                        className="font-medium text-ink transition-colors hover:text-accent-text"
                      >
                        {app.name}
                      </Link>
                      <div className="ui-mono-id text-[11px] text-ink-muted">{app.app_id}</div>
                    </td>
                    <td className="ui-td hidden font-mono text-[11px] uppercase text-ink-secondary md:table-cell">
                      {app.source_type}
                    </td>
                    <td className="ui-td whitespace-nowrap">
                      <StateBadge value={app.desired_state} />
                    </td>
                    <td className="ui-td whitespace-nowrap">
                      <StateBadge value={app.actual_state} />
                    </td>
                    <td className="ui-td whitespace-nowrap">
                      {app.routing_enabled && app.subdomain ? (
                        <Link
                          to="/routes"
                          className="inline-flex items-center gap-1 font-mono text-[11px] text-[var(--status-info-text)] transition-colors hover:text-ink"
                        >
                          <Globe className="h-3 w-3 shrink-0" strokeWidth={1.75} aria-hidden="true" />
                          {app.subdomain}
                        </Link>
                      ) : (
                        <span className="text-ink-muted">Disabled</span>
                      )}
                    </td>
                    <td className="ui-td hidden whitespace-nowrap text-ink-secondary tabular-nums md:table-cell">
                      {formatTimestamp(app.updated_at)}
                    </td>
                    <td className="ui-td whitespace-nowrap text-right">
                      <Link
                        to={`/apps/${encodeURIComponent(app.app_id)}`}
                        className="text-[11px] font-medium text-ink-secondary transition-colors hover:text-ink"
                      >
                        Open →
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {filteredApps.length === 0 && (
            <div className="border-t border-hairline py-8 text-center text-xs text-ink-muted">
              No loaded applications match your filter.
            </div>
          )}
          <div className="border-t border-hairline">
            <CursorLoadMore
              hasMore={Boolean(query.hasNextPage)}
              loading={query.isFetchingNextPage}
              onLoadMore={() => void query.fetchNextPage()}
              loadedCount={allApps.length}
            />
          </div>
        </div>
      )}

      <RegisterAppDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        onRegistered={() => {
          void queryClient.invalidateQueries({ queryKey: ["apps"] });
          void queryClient.invalidateQueries({ queryKey: ["overview-apps"] });
        }}
      />
    </div>
  );
}
