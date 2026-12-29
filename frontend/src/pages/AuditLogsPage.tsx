import { Fragment, useMemo, useState, type FormEvent } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, FileText } from "lucide-react";
import { auditApi, type AuditFilters } from "../api/endpoints";
import type { AuditEvent } from "../api/types";
import { CursorLoadMore } from "../components/CursorLoadMore";
import { EmptyState } from "../components/EmptyState";
import { PageHeader } from "../components/PageHeader";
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
    <div className="space-y-5">
      <PageHeader
        title="Audit Logs"
        description="Append-only, sanitized security and lifecycle event history."
      />

      <form
        onSubmit={handleApply}
        className="ui-panel grid grid-cols-1 gap-2.5 p-3 sm:grid-cols-2 lg:grid-cols-5"
      >
        <input
          type="text"
          aria-label="Filter action"
          placeholder="action (exact)"
          value={draft.action ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, action: ev.target.value }))}
          className="ui-input py-1.5 font-mono text-xs"
        />
        <input
          type="text"
          aria-label="Filter target type"
          placeholder="target_type (exact)"
          value={draft.target_type ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, target_type: ev.target.value }))}
          className="ui-input py-1.5 font-mono text-xs"
        />
        <input
          type="text"
          aria-label="Filter target ID"
          placeholder="target_id (exact)"
          value={draft.target_id ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, target_id: ev.target.value }))}
          className="ui-input py-1.5 font-mono text-xs"
        />
        <select
          aria-label="Filter outcome"
          value={draft.outcome ?? ""}
          onChange={(ev) => setDraft((prev) => ({ ...prev, outcome: ev.target.value }))}
          className="ui-input py-1.5 text-xs"
        >
          <option value="">All outcomes</option>
          <option value="success">success</option>
          <option value="failure">failure</option>
          <option value="denied">denied</option>
        </select>
        <div className="flex items-center gap-2">
          <button type="submit" className="ui-btn-primary flex-1">
            Apply
          </button>
          <button type="button" onClick={handleReset} className="ui-btn-secondary">
            Reset
          </button>
        </div>
      </form>

      {query.error != null && <ProblemAlert error={query.error} />}

      {query.isLoading ? (
        <div className="py-12 text-center text-xs text-ink-secondary">Loading audit events…</div>
      ) : events.length === 0 ? (
        <EmptyState
          icon={<FileText className="h-5 w-5" strokeWidth={1.5} />}
          title="No audit events found"
          description="Try clearing or adjusting your exact-match filters."
        />
      ) : (
        <div className="ui-panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-hairline bg-surface">
                <tr>
                  <th className="w-8 px-3 py-2.5" />
                  <th className="ui-th">Timestamp</th>
                  <th className="ui-th">Action</th>
                  <th className="ui-th">Target</th>
                  <th className="ui-th">Actor</th>
                  <th className="ui-th">Outcome</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-hairline">
                {events.map((event) => {
                  const isExpanded = expandedId === event.id;
                  return (
                    <Fragment key={event.id}>
                      <tr
                        className="cursor-pointer transition-colors hover:bg-subtle"
                        onClick={() => setExpandedId(isExpanded ? null : event.id)}
                      >
                        <td className="px-3 py-2.5 text-ink-muted">
                          <button
                            type="button"
                            aria-label={isExpanded ? "Collapse details" : "Expand details"}
                            className="rounded p-0.5 hover:bg-elevated hover:text-ink"
                          >
                            {isExpanded ? (
                              <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.75} />
                            )}
                          </button>
                        </td>
                        <td className="ui-td text-ink-secondary tabular-nums">
                          {formatTs(event.created_at)}
                        </td>
                        <td className="ui-td ui-mono-id text-ink">{event.action}</td>
                        <td className="ui-td ui-mono-id text-ink-secondary">
                          {event.target_type}:{event.target_id}
                        </td>
                        <td className="ui-td text-ink-secondary">
                          {event.actor_type}
                          {event.actor_id ? (
                            <span className="font-mono text-ink-muted">
                              {" "}
                              ({event.actor_id.slice(0, 8)})
                            </span>
                          ) : (
                            ""
                          )}
                        </td>
                        <td className="ui-td">
                          <StateBadge value={event.outcome} />
                        </td>
                      </tr>
                      {isExpanded && (
                        <tr key={`${event.id}-details`} className="bg-canvas">
                          <td colSpan={6} className="border-t border-hairline px-6 py-4">
                            <div className="mb-2 flex flex-wrap gap-x-5 gap-y-1 font-mono text-[11px] text-ink-muted tabular-nums">
                              <span>Event ID: {event.id}</span>
                              <span>Request ID: {event.request_id ?? "—"}</span>
                              <span>Source IP: {event.source_ip ?? "—"}</span>
                            </div>
                            <pre className="overflow-x-auto rounded-md border border-hairline bg-surface p-3 font-mono text-[11px] leading-relaxed text-ink">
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
          <div className="border-t border-hairline">
            <CursorLoadMore
              hasMore={Boolean(query.hasNextPage)}
              loading={query.isFetchingNextPage}
              onLoadMore={() => void query.fetchNextPage()}
              loadedCount={events.length}
            />
          </div>
        </div>
      )}
    </div>
  );
}
