import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Boxes, Globe, Plus, Search } from "lucide-react";
import { appsApi } from "../api/endpoints";
import type { AppSummary } from "../api/types";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { ProblemAlert } from "../components/ProblemAlert";
import { StateBadge } from "../components/StateBadge";
import { RegisterAppDrawer } from "./RegisterAppDrawer";

function formatTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString();
}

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
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-100">Applications</h1>
          <p className="text-xs text-slate-400">
            Registered services managed by Lovshik Hub.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setDrawerOpen(true)}
          className="inline-flex items-center gap-1.5 rounded-md bg-sky-500 px-3.5 py-2 text-xs font-medium text-slate-950 transition hover:bg-sky-400"
        >
          <Plus className="h-3.5 w-3.5" />
          Register App
        </button>
      </div>

      <section aria-label="Application summary metrics" className="space-y-1.5">
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
          {[
            { label: "Registered", value: kpis.registered, tone: "text-slate-100" },
            { label: "Running Healthy", value: kpis.runningHealthy, tone: "text-emerald-300" },
            { label: "Degraded / Failed", value: kpis.degradedOrFailed, tone: "text-rose-300" },
            { label: "Stopped", value: kpis.stopped, tone: "text-slate-300" },
            { label: "Routed", value: kpis.routed, tone: "text-sky-300" },
          ].map((card) => (
            <div
              key={card.label}
              className="rounded-lg border border-slate-800 bg-slate-900/70 px-4 py-3"
            >
              <div className="text-[11px] font-medium text-slate-400">{card.label}</div>
              <div className={`mt-1 text-2xl font-semibold tabular-nums ${card.tone}`}>
                {card.value}
              </div>
            </div>
          ))}
        </div>
        {query.hasNextPage && (
          <p className="text-[11px] text-amber-300/80">
            Counts reflect loaded pages only. Load more to include remaining applications.
          </p>
        )}
      </section>

      <div className="flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[200px]">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
          <input
            type="search"
            value={search}
            onChange={(ev) => setSearch(ev.target.value)}
            placeholder="Filter by app ID, name, or subdomain…"
            className="w-full rounded-md border border-slate-800 bg-slate-900 py-2 pl-8 pr-3 text-xs text-slate-100 placeholder-slate-500 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
          />
        </div>
        <select
          aria-label="Filter by actual state"
          value={stateFilter}
          onChange={(ev) => setStateFilter(ev.target.value)}
          className="rounded-md border border-slate-800 bg-slate-900 px-3 py-2 text-xs text-slate-200 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500"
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
        <div className="py-12 text-center text-sm text-slate-400">Loading applications…</div>
      ) : allApps.length === 0 ? (
        <EmptyState
          icon={<Boxes className="h-5 w-5" />}
          title="No applications registered"
          description="Register your first hub-app.yaml and compose.yaml pair to inspect and manage its lifecycle."
          action={
            <button
              type="button"
              onClick={() => setDrawerOpen(true)}
              className="rounded-md bg-sky-500 px-3.5 py-2 text-xs font-medium text-slate-950 hover:bg-sky-400"
            >
              Register App
            </button>
          }
        />
      ) : (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/50">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-4 py-3 font-medium">Application</th>
                  <th className="px-4 py-3 font-medium">Source</th>
                  <th className="px-4 py-3 font-medium">Desired</th>
                  <th className="px-4 py-3 font-medium">Actual</th>
                  <th className="px-4 py-3 font-medium">Ingress</th>
                  <th className="px-4 py-3 font-medium">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {filteredApps.map((app) => (
                  <tr key={app.app_id} className="transition hover:bg-slate-800/30">
                    <td className="px-4 py-3">
                      <Link
                        to={`/apps/${encodeURIComponent(app.app_id)}`}
                        className="font-medium text-sky-300 hover:text-sky-200"
                      >
                        {app.name}
                      </Link>
                      <div className="font-mono text-[11px] text-slate-500">{app.app_id}</div>
                    </td>
                    <td className="px-4 py-3 font-mono uppercase text-slate-300">
                      {app.source_type}
                    </td>
                    <td className="px-4 py-3">
                      <StateBadge value={app.desired_state} />
                    </td>
                    <td className="px-4 py-3">
                      <StateBadge value={app.actual_state} />
                    </td>
                    <td className="px-4 py-3">
                      {app.routing_enabled && app.subdomain ? (
                        <Link
                          to="/routes"
                          className="inline-flex items-center gap-1 font-mono text-emerald-300 hover:text-emerald-200"
                        >
                          <Globe className="h-3 w-3" />
                          {app.subdomain}
                        </Link>
                      ) : (
                        <span className="text-slate-500">Disabled</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-slate-400 tabular-nums">
                      {formatTimestamp(app.updated_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {filteredApps.length === 0 && (
            <div className="py-8 text-center text-xs text-slate-500">
              No loaded applications match your filter.
            </div>
          )}
          <CursorLoadMore
            hasMore={Boolean(query.hasNextPage)}
            loading={query.isFetchingNextPage}
            onLoadMore={() => void query.fetchNextPage()}
            loadedCount={allApps.length}
          />
        </div>
      )}

      <RegisterAppDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        onRegistered={() => {
          void queryClient.invalidateQueries({ queryKey: ["apps"] });
        }}
      />
    </div>
  );
}
