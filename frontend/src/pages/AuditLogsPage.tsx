import { Fragment, useMemo, useState, type FormEvent } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, FileText } from "lucide-react";
import { auditApi, type AuditFilters } from "../api/endpoints";
import type { AuditEvent } from "../api/types";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { ProblemAlert } from "../components/ProblemAlert";
import { StateBadge } from "../components/StateBadge";

function formatTs(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export function AuditLogsPage() {
  const [draft, setDraft] = useState<AuditFilters>({
    action: "",
    target_type: "",
    target_id: "",
    outcome: "",
  });
  const [applied, setApplied] = useState<AuditFilters>({});
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const query = useInfiniteQuery({
    queryKey: ["audit-logs", applied],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      auditApi.list({
        ...applied,
        limit: 50,
        cursor: pageParam,
      }),
    getNextPageParam: (lastPage) =>
      lastPage.pagination.has_more ? lastPage.pagination.next_cursor : undefined,
  });

  const events = useMemo<AuditEvent[]>(
    () => query.data?.pages.flatMap((page) => page.items) ?? [],
    [query.data],
  );

  function handleApply(ev: FormEvent) {
    ev.preventDefault();
    setApplied({
      action: draft.action?.trim() || undefined,
      target_type: draft.target_type?.trim() || undefined,
      target_id: draft.target_id?.trim() || undefined,
      outcome: draft.outcome?.trim() || undefined,
    });
    setExpandedId(null);
  }

  function handleReset() {
    setDraft({ action: "", target_type: "", target_id: "", outcome: "" });
    setApplied({});
    setExpandedId(null);
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-slate-100">Audit Logs</h1>
        <p className="text-xs text-slate-400">
          Append-only, sanitized security and lifecycle event history.
        </p>
      </div>

      <form
        onSubmit={handleApply}
        className="grid grid-cols-1 gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4 sm:grid-cols-2 lg:grid-cols-5"
      >
        <input
          type="text"
          aria-label="Filter action"
          placeholder="action (exact)"
          value={draft.action ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, action: ev.target.value }))}
          className="rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 placeholder-slate-500"
        />
        <input
          type="text"
          aria-label="Filter target type"
          placeholder="target_type (exact)"
          value={draft.target_type ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, target_type: ev.target.value }))}
          className="rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 placeholder-slate-500"
        />
        <input
          type="text"
          aria-label="Filter target ID"
          placeholder="target_id (exact)"
          value={draft.target_id ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, target_id: ev.target.value }))}
          className="rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 placeholder-slate-500"
        />
        <select
          aria-label="Filter outcome"
          value={draft.outcome ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, outcome: ev.target.value }))}
          className="rounded-md border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200"
        >
          <option value="">All outcomes</option>
          <option value="success">success</option>
          <option value="failure">failure</option>
          <option value="denied">denied</option>
        </select>
        <div className="flex items-center gap-2">
          <button
            type="submit"
            className="flex-1 rounded-md bg-sky-500 px-3 py-1.5 text-xs font-medium text-slate-950 hover:bg-sky-400"
          >
            Apply
          </button>
          <button
            type="button"
            onClick={handleReset}
            className="rounded-md border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800"
          >
            Reset
          </button>
        </div>
      </form>

      {query.error != null && <ProblemAlert error={query.error} />}

      {query.isLoading ? (
        <div className="py-12 text-center text-sm text-slate-400">Loading audit events…</div>
      ) : events.length === 0 ? (
        <EmptyState
          icon={<FileText className="h-5 w-5" />}
          title="No audit events found"
          description="Try clearing or adjusting your exact-match filters."
        />
      ) : (
        <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/50">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-slate-900 text-[11px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="w-8 px-3 py-3" />
                  <th className="px-4 py-3 font-medium">Timestamp</th>
                  <th className="px-4 py-3 font-medium">Action</th>
                  <th className="px-4 py-3 font-medium">Target</th>
                  <th className="px-4 py-3 font-medium">Actor</th>
                  <th className="px-4 py-3 font-medium">Outcome</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/70">
                {events.map((event) => {
                  const isExpanded = expandedId === event.id;
                  return (
                    <Fragment key={event.id}>
                      <tr
                        className="cursor-pointer transition hover:bg-slate-800/30"
                        onClick={() => setExpandedId(isExpanded ? null : event.id)}
                      >
                        <td className="px-3 py-3 text-slate-500">
                          <button
                            type="button"
                            aria-label={isExpanded ? "Collapse details" : "Expand details"}
                            className="rounded p-0.5 hover:bg-slate-700"
                          >
                            {isExpanded ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                          </button>
                        </td>
                        <td className="px-4 py-3 text-slate-400 tabular-nums">
                          {formatTs(event.created_at)}
                        </td>
                        <td className="px-4 py-3 font-mono text-slate-100">{event.action}</td>
                        <td className="px-4 py-3 font-mono text-slate-300">
                          {event.target_type}:{event.target_id}
                        </td>
                        <td className="px-4 py-3 text-slate-300">
                          {event.actor_type}
                          {event.actor_id ? ` (${event.actor_id.slice(0, 8)})` : ""}
                        </td>
                        <td className="px-4 py-3">
                          <StateBadge value={event.outcome} />
                        </td>
                      </tr>
                      {isExpanded && (
                        <tr key={`${event.id}-details`} className="bg-slate-950/70">
                          <td colSpan={6} className="px-6 py-4">
                            <div className="mb-2 flex flex-wrap gap-4 font-mono text-[11px] text-slate-400">
                              <span>Event ID: {event.id}</span>
                              <span>Request ID: {event.request_id ?? "—"}</span>
                              <span>Source IP: {event.source_ip ?? "—"}</span>
                            </div>
                            <pre className="overflow-x-auto rounded-md border border-slate-800 bg-slate-900 p-3 font-mono text-[11px] text-slate-200">
                              {JSON.stringify(event.details, null, 2)}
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
          <CursorLoadMore
            hasMore={Boolean(query.hasNextPage)}
            loading={query.isFetchingNextPage}
            onLoadMore={() => void query.fetchNextPage()}
            loadedCount={events.length}
          />
        </div>
      )}
    </div>
  );
}
