import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowDown,
  Download,
  Pause,
  Play,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { HubProblemError } from "../../api/client";
import { observabilityApi } from "../../api/endpoints";
import type { AppDetail, LogEntry } from "../../api/types";
import { ProblemAlert } from "../../components/ProblemAlert";

const MAX_LOG_BUFFER = 5000;
const HISTORICAL_TAILS = [100, 200, 500, 1000, 2000] as const;
const LIVE_TAILS = [0, 50, 100, 200, 500] as const;
const RETRY_BACKOFF_MS = [3000, 6000, 12000, 30000] as const;

type LogMode = "historical" | "live";
type StreamFilter = "all" | "stdout" | "stderr";

function clampBuffer(entries: LogEntry[]): { items: LogEntry[]; trimmed: boolean } {
  if (entries.length <= MAX_LOG_BUFFER) {
    return { items: entries, trimmed: false };
  }
  return { items: entries.slice(entries.length - MAX_LOG_BUFFER), trimmed: true };
}

export function LogsTab({ app }: { app: AppDetail }) {
  const [mode, setMode] = useState<LogMode>("historical");
  const [service, setService] = useState<string>("");
  const [histTail, setHistTail] = useState<number>(200);
  const [liveTail, setLiveTail] = useState<number>(50);
  const [streamFilter, setStreamFilter] = useState<StreamFilter>("all");
  const [textFilter, setTextFilter] = useState<string>("");
  const [discoveredServices, setDiscoveredServices] = useState<string[]>([]);

  // Live streaming state
  const [paused, setPaused] = useState(false);
  const [liveEntries, setLiveEntries] = useState<LogEntry[]>([]);
  const [liveTrimmed, setLiveTrimmed] = useState(false);
  const [liveStatus, setLiveStatus] = useState<string>("Idle");
  const [lastHeartbeat, setLastHeartbeat] = useState<string | null>(null);
  const [streamNotice, setStreamNotice] = useState<string | null>(null);
  const [streamError, setStreamError] = useState<unknown>(null);
  const [autoScroll, setAutoScroll] = useState(true);
  const [reconnectSeq, setReconnectSeq] = useState(0);

  const eventSourceRef = useRef<EventSource | null>(null);
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const retryAttemptRef = useRef(0);
  const lastEventIdRef = useRef<string | null>(null);
  const lastTimestampRef = useRef<string | null>(null);
  const resumeSinceRef = useRef<string | undefined>(undefined);
  const resumeTailRef = useRef<number | undefined>(undefined);
  const viewportRef = useRef<HTMLDivElement | null>(null);

  const histQuery = useQuery({
    queryKey: ["app-logs", app.app_id, service, histTail, streamFilter],
    queryFn: () =>
      observabilityApi.getAppLogs(app.app_id, {
        service: service || undefined,
        tail: histTail,
        stream: streamFilter,
      }),
    enabled: mode === "historical",
  });

  useEffect(() => {
    if (histQuery.data?.services && histQuery.data.services.length > 0) {
      setDiscoveredServices((prev) => {
        const merged = new Set([...prev, ...histQuery.data!.services]);
        return Array.from(merged).sort();
      });
    }
  }, [histQuery.data]);

  const closeStream = useCallback(() => {
    if (retryTimerRef.current !== null) {
      clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    if (eventSourceRef.current !== null) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (mode !== "live" || paused) {
      closeStream();
      if (mode === "live" && paused) {
        setLiveStatus("Paused");
      }
      return;
    }

    let cancelled = false;
    setStreamError(null);
    setStreamNotice(null);
    setLiveStatus("Connecting…");

    const connectSince = resumeSinceRef.current;
    const connectTail = resumeTailRef.current ?? liveTail;
    resumeSinceRef.current = undefined;
    resumeTailRef.current = undefined;

    const url = observabilityApi.buildLogsStreamUrl(app.app_id, {
      service: service || undefined,
      tail: connectSince ? 0 : connectTail,
      since: connectSince,
      stream: streamFilter,
    });

    const es = new EventSource(url, { withCredentials: true });
    eventSourceRef.current = es;

    es.onopen = () => {
      if (cancelled) return;
      retryAttemptRef.current = 0;
      setLiveStatus("Live");
    };

    es.addEventListener("log", (ev) => {
      if (cancelled) return;
      const msgEvent = ev as MessageEvent<string>;
      try {
        const parsed = JSON.parse(msgEvent.data) as Record<string, unknown>;
        const eventId = msgEvent.lastEventId || String(parsed.event_id ?? parsed.id ?? "");
        if (eventId && eventId === lastEventIdRef.current) {
          return;
        }
        const entry: LogEntry = {
          id: eventId || `${Date.now()}-${Math.random()}`,
          timestamp: String(parsed.timestamp ?? ""),
          service: String(parsed.service ?? ""),
          container_id: String(parsed.container_id ?? ""),
          stream: parsed.stream === "stderr" ? "stderr" : "stdout",
          message: String(parsed.message ?? ""),
          truncated: Boolean(parsed.truncated),
        };
        if (eventId) lastEventIdRef.current = eventId;
        if (entry.timestamp) lastTimestampRef.current = entry.timestamp;
        if (entry.service) {
          setDiscoveredServices((prev) =>
            prev.includes(entry.service) ? prev : [...prev, entry.service].sort(),
          );
        }
        setLiveEntries((prev) => {
          const next = clampBuffer([...prev, entry]);
          if (next.trimmed) setLiveTrimmed(true);
          return next.items;
        });
      } catch {
        // Ignore unparseable SSE event frame safely.
      }
    });

    es.addEventListener("heartbeat", (ev) => {
      if (cancelled) return;
      const msgEvent = ev as MessageEvent<string>;
      try {
        const parsed = JSON.parse(msgEvent.data) as { ts?: string };
        setLastHeartbeat(parsed.ts ?? new Date().toISOString());
      } catch {
        setLastHeartbeat(new Date().toISOString());
      }
    });

    es.addEventListener("end", (ev) => {
      if (cancelled) return;
      const msgEvent = ev as MessageEvent<string>;
      let reason = "completed";
      try {
        const parsed = JSON.parse(msgEvent.data) as { reason?: string; last_event_id?: string };
        if (parsed.reason) reason = parsed.reason;
        if (parsed.last_event_id) lastEventIdRef.current = parsed.last_event_id;
      } catch {
        // Use fallback reason.
      }
      setLiveStatus(`Ended (${reason})`);
      es.close();
      if (eventSourceRef.current === es) {
        eventSourceRef.current = null;
      }
    });

    es.addEventListener("error", (ev) => {
      if (cancelled) return;
      const msgEvent = ev as MessageEvent<string>;
      if (typeof msgEvent.data === "string" && msgEvent.data.length > 0) {
        try {
          const parsed = JSON.parse(msgEvent.data) as { code?: string; message?: string };
          const code = parsed.code ?? "LOG_STREAM_ERROR";
          const msg = parsed.message ?? "Stream reported an error.";
          setStreamNotice(`${code}: ${msg}`);
          return;
        } catch {
          // Fall through to generic notice.
        }
      }
    });

    es.onerror = () => {
      if (cancelled) return;
      es.close();
      if (eventSourceRef.current === es) {
        eventSourceRef.current = null;
      }
      setLiveStatus("Diagnosing…");

      void observabilityApi
        .getAppLogs(app.app_id, { tail: 1 })
        .then(() => {
          if (cancelled) return;
          const idx = Math.min(retryAttemptRef.current, RETRY_BACKOFF_MS.length - 1);
          const delay = RETRY_BACKOFF_MS[idx];
          retryAttemptRef.current += 1;
          setLiveStatus(`Retrying in ${Math.round(delay / 1000)}s…`);
          retryTimerRef.current = setTimeout(() => {
            if (!cancelled) {
              resumeSinceRef.current = lastTimestampRef.current ?? undefined;
              resumeTailRef.current = 0;
              setReconnectSeq((s) => s + 1);
            }
          }, delay);
        })
        .catch((probeErr: unknown) => {
          if (cancelled) return;
          if (probeErr instanceof HubProblemError && probeErr.status === 401) {
            setLiveStatus("Session expired");
            setStreamError(probeErr);
            return;
          }
          if (
            probeErr instanceof HubProblemError &&
            (probeErr.status === 503 || probeErr.code === "AGENT_UNAVAILABLE")
          ) {
            setLiveStatus("AGENT_UNAVAILABLE");
            setStreamError(probeErr);
            return;
          }
          const idx = Math.min(retryAttemptRef.current, RETRY_BACKOFF_MS.length - 1);
          const delay = RETRY_BACKOFF_MS[idx];
          retryAttemptRef.current += 1;
          setLiveStatus(`Retrying in ${Math.round(delay / 1000)}s…`);
          retryTimerRef.current = setTimeout(() => {
            if (!cancelled) {
              resumeSinceRef.current = lastTimestampRef.current ?? undefined;
              resumeTailRef.current = 0;
              setReconnectSeq((s) => s + 1);
            }
          }, delay);
        });
    };

    return () => {
      cancelled = true;
      closeStream();
    };
  }, [mode, paused, app.app_id, service, liveTail, streamFilter, reconnectSeq, closeStream]);

  const rawEntries = mode === "historical" ? histQuery.data?.entries ?? [] : liveEntries;

  const filteredEntries = useMemo(() => {
    const q = textFilter.trim().toLowerCase();
    if (!q) return rawEntries;
    return rawEntries.filter(
      (e) =>
        e.message.toLowerCase().includes(q) ||
        e.service.toLowerCase().includes(q),
    );
  }, [rawEntries, textFilter]);

  useEffect(() => {
    if (autoScroll && viewportRef.current) {
      viewportRef.current.scrollTop = viewportRef.current.scrollHeight;
    }
  }, [filteredEntries, autoScroll]);

  function handleViewportScroll() {
    const el = viewportRef.current;
    if (!el) return;
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
    if (!nearBottom && autoScroll) {
      setAutoScroll(false);
    }
  }

  function handleModeChange(nextMode: LogMode) {
    if (nextMode === mode) return;
    closeStream();
    setPaused(false);
    setStreamError(null);
    setStreamNotice(null);
    setMode(nextMode);
  }

  function handlePauseResume() {
    if (paused) {
      resumeSinceRef.current = lastTimestampRef.current ?? undefined;
      resumeTailRef.current = 0;
      setPaused(false);
    } else {
      closeStream();
      setPaused(true);
    }
  }

  function handleClear() {
    if (mode === "live") {
      setLiveEntries([]);
      setLiveTrimmed(false);
      lastEventIdRef.current = null;
      lastTimestampRef.current = null;
    }
  }

  function handleDownload() {
    const lines = filteredEntries.map(
      (e) => `${e.timestamp} [${e.service || "app"}] ${e.stream.toUpperCase()} ${e.message}`,
    );
    const blob = new Blob([lines.join("\n") + (lines.length > 0 ? "\n" : "")], {
      type: "text/plain;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${app.app_id}-logs.log`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }

  function handleRetryLive() {
    retryAttemptRef.current = 0;
    resumeSinceRef.current = lastTimestampRef.current ?? undefined;
    resumeTailRef.current = lastTimestampRef.current ? 0 : liveTail;
    setStreamError(null);
    setStreamNotice(null);
    setPaused(false);
    setReconnectSeq((s) => s + 1);
  }

  return (
    <div className="space-y-3">
      {streamNotice && (
        <div
          role="alert"
          className="flex items-center gap-2 rounded-md border border-hairline border-l-2 border-l-[var(--status-warning)] bg-subtle px-3.5 py-2 text-xs text-ink"
        >
          <AlertTriangle
            className="h-3.5 w-3.5 shrink-0 text-[var(--status-warning)]"
            strokeWidth={1.75}
          />
          <span>{streamNotice}</span>
        </div>
      )}

      {mode === "historical" && histQuery.error != null && (
        <ProblemAlert error={histQuery.error} />
      )}

      {mode === "live" && streamError != null && (
        <div className="space-y-2">
          <ProblemAlert error={streamError} />
          <button type="button" onClick={handleRetryLive} className="ui-btn-secondary">
            <RefreshCw className="h-3.5 w-3.5" strokeWidth={1.75} />
            Retry
          </button>
        </div>
      )}

      <div className="overflow-hidden rounded-lg border border-hairline bg-canvas">
        {/* Single-row hairline terminal toolbar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline bg-surface px-3 py-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-md border border-strong bg-canvas p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => handleModeChange("historical")}
                className={`rounded px-2.5 py-0.5 font-medium transition-colors ${
                  mode === "historical"
                    ? "bg-subtle text-ink"
                    : "text-ink-muted hover:text-ink-secondary"
                }`}
              >
                Historical
              </button>
              <button
                type="button"
                onClick={() => handleModeChange("live")}
                className={`rounded px-2.5 py-0.5 font-medium transition-colors ${
                  mode === "live"
                    ? "bg-subtle text-[var(--status-healthy-text)]"
                    : "text-ink-muted hover:text-ink-secondary"
                }`}
              >
                Live
              </button>
            </div>

            <select
              aria-label="Service filter"
              value={service}
              onChange={(e) => setService(e.target.value)}
              className="ui-input w-auto py-1 text-[11px]"
            >
              <option value="">All services</option>
              {discoveredServices.map((svc) => (
                <option key={svc} value={svc}>
                  {svc}
                </option>
              ))}
            </select>

            <select
              aria-label="Stream filter"
              value={streamFilter}
              onChange={(e) => setStreamFilter(e.target.value as StreamFilter)}
              className="ui-input w-auto py-1 text-[11px]"
            >
              <option value="all">All streams</option>
              <option value="stdout">stdout</option>
              <option value="stderr">stderr</option>
            </select>

            <select
              aria-label="Tail lines"
              value={mode === "historical" ? histTail : liveTail}
              onChange={(e) => {
                const val = Number(e.target.value);
                if (mode === "historical") setHistTail(val);
                else setLiveTail(val);
              }}
              className="ui-input w-auto py-1 text-[11px] tabular-nums"
            >
              {(mode === "historical" ? HISTORICAL_TAILS : LIVE_TAILS).map((n) => (
                <option key={n} value={n}>
                  tail {n}
                </option>
              ))}
            </select>

            <input
              type="text"
              aria-label="Filter log text"
              placeholder="Filter text…"
              value={textFilter}
              onChange={(e) => setTextFilter(e.target.value)}
              className="ui-input w-40 py-1 font-mono text-[11px] sm:w-48"
            />
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {mode === "live" && (
              <span className="inline-flex items-center gap-1.5 pr-1 text-[11px] text-ink-secondary">
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    liveStatus === "Live"
                      ? "bg-[var(--status-healthy)]"
                      : liveStatus === "Paused"
                        ? "bg-[var(--status-warning)]"
                        : liveStatus.startsWith("Ended")
                          ? "bg-[var(--status-neutral)]"
                          : "bg-[var(--status-info)]"
                  }`}
                  aria-hidden="true"
                />
                <span data-testid="live-status">{liveStatus}</span>
              </span>
            )}

            {mode === "historical" ? (
              <button
                type="button"
                onClick={() => void histQuery.refetch()}
                disabled={histQuery.isFetching}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                <RefreshCw
                  className={`h-3 w-3 ${histQuery.isFetching ? "animate-spin" : ""}`}
                  strokeWidth={1.75}
                />
                Refresh
              </button>
            ) : (
              <button
                type="button"
                onClick={handlePauseResume}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                {paused ? (
                  <Play className="h-3 w-3 text-[var(--status-healthy)]" strokeWidth={1.75} />
                ) : (
                  <Pause className="h-3 w-3 text-[var(--status-warning)]" strokeWidth={1.75} />
                )}
                {paused ? "Resume" : "Pause"}
              </button>
            )}

            <label className="inline-flex cursor-pointer items-center gap-1.5 px-1 text-[11px] text-ink-secondary">
              <input
                type="checkbox"
                checked={autoScroll}
                onChange={(e) => setAutoScroll(e.target.checked)}
              />
              Auto-scroll
            </label>

            {mode === "live" && (
              <button
                type="button"
                onClick={handleClear}
                className="ui-btn-secondary py-1 text-[11px]"
              >
                <Trash2 className="h-3 w-3" strokeWidth={1.75} />
                Clear
              </button>
            )}

            <button
              type="button"
              onClick={handleDownload}
              className="ui-btn-secondary py-1 text-[11px]"
            >
              <Download className="h-3 w-3" strokeWidth={1.75} />
              Download
            </button>
          </div>
        </div>

        {/* Terminal viewport */}
        <div className="relative">
          <div
            ref={viewportRef}
            onScroll={handleViewportScroll}
            className="h-[30rem] overflow-y-auto bg-canvas px-3 py-2 font-mono text-[12px] leading-5"
          >
            {mode === "historical" && histQuery.isLoading ? (
              <div className="py-12 text-center text-xs text-ink-muted">Loading logs…</div>
            ) : filteredEntries.length === 0 ? (
              <div className="py-12 text-center text-xs text-ink-muted">
                No log lines to display.
              </div>
            ) : (
              filteredEntries.map((entry) => (
                <div
                  key={entry.id}
                  className="flex items-baseline gap-2.5 rounded px-1 py-0.5 transition-colors hover:bg-surface"
                >
                  <span className="shrink-0 text-[11px] text-ink-muted tabular-nums">
                    {entry.timestamp.slice(11, 23) || entry.timestamp}
                  </span>
                  <span className="shrink-0 rounded border border-hairline bg-surface px-1.5 text-[10px] leading-4 text-ink-secondary">
                    {entry.service || "app"}
                  </span>
                  <span
                    className={`shrink-0 text-[10px] uppercase ${
                      entry.stream === "stderr" ? "text-[var(--status-critical-text)]" : "text-ink-muted"
                    }`}
                  >
                    {entry.stream}
                  </span>
                  {entry.truncated && (
                    <span className="shrink-0 rounded border border-[rgba(234,179,8,0.28)] bg-[rgba(234,179,8,0.08)] px-1 text-[10px] leading-4 text-[var(--status-warning-text)]">
                      trunc
                    </span>
                  )}
                  <span className="whitespace-pre-wrap break-all text-ink">{entry.message}</span>
                </div>
              ))
            )}
          </div>

          {!autoScroll && filteredEntries.length > 0 && (
            <button
              type="button"
              onClick={() => {
                setAutoScroll(true);
                if (viewportRef.current) {
                  viewportRef.current.scrollTop = viewportRef.current.scrollHeight;
                }
              }}
              className="ui-btn-secondary absolute bottom-3 right-4 py-1 text-[11px]"
            >
              <ArrowDown className="h-3 w-3" strokeWidth={1.75} />
              Jump to bottom
            </button>
          )}
        </div>

        {/* Minimal status footer */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline bg-surface px-3 py-1.5 text-[11px] text-ink-muted tabular-nums">
          <div className="flex items-center gap-2">
            <span>
              {filteredEntries.length.toLocaleString()} line
              {filteredEntries.length === 1 ? "" : "s"}
            </span>
            {mode === "live" && liveTrimmed && (
              <span className="text-[var(--status-warning-text)]">Showing newest 5,000 lines</span>
            )}
          </div>
          <span className="font-mono">
            {mode === "live" && lastHeartbeat
              ? `Last heartbeat: ${new Date(lastHeartbeat).toLocaleTimeString()}`
              : `buffer max ${MAX_LOG_BUFFER.toLocaleString()}`}
          </span>
        </div>
      </div>
    </div>
  );
}
