import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { appsApi, deploymentsApi } from "../api/endpoints";
import { ProblemAlert } from "../components/ProblemAlert";
import { StateBadge } from "../components/StateBadge";
import { OverviewLifecycleTab } from "./app-detail/OverviewLifecycleTab";
import { DeploymentsTab } from "./app-detail/DeploymentsTab";
import { RuntimeTab } from "./app-detail/RuntimeTab";
import { RoutesTab } from "./app-detail/RoutesTab";
import { PortsTab } from "./app-detail/PortsTab";
import { OverridesTab } from "./app-detail/OverridesTab";
import { SecretsTab } from "./app-detail/SecretsTab";
import { LogsTab } from "./app-detail/LogsTab";
import { BackupsTab } from "./app-detail/BackupsTab";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "deployments", label: "Deployments" },
  { id: "runtime", label: "Runtime" },
  { id: "routes", label: "Routes" },
  { id: "ports", label: "Ports" },
  { id: "overrides", label: "Overrides" },
  { id: "secrets", label: "Secrets" },
  { id: "logs", label: "Logs" },
  { id: "backups", label: "Backups" },
] as const;

type TabId = (typeof TABS)[number]["id"];
const VALID_TAB_IDS = new Set<string>(TABS.map((t) => t.id));

function resolveTab(raw: string | null): TabId {
  if (raw && VALID_TAB_IDS.has(raw)) {
    return raw as TabId;
  }
  return "overview";
}

interface CompletedBanner {
  deploymentId: string;
  action: string;
  status: "succeeded" | "failed";
  errorSummary: string | null;
}

export function AppDetailShellPage() {
  const { appId = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const activeTab = resolveTab(searchParams.get("tab"));

  const [pollingDeploymentId, setPollingDeploymentId] = useState<string | null>(null);
  const [completedBanner, setCompletedBanner] = useState<CompletedBanner | null>(null);
  const [inspectDeploymentId, setInspectDeploymentId] = useState<string | null>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  const appQuery = useQuery({
    queryKey: ["app", appId],
    queryFn: () => appsApi.get(appId),
    enabled: Boolean(appId),
  });

  const pollQuery = useQuery({
    queryKey: ["deployment-poll", pollingDeploymentId],
    queryFn: () => deploymentsApi.get(pollingDeploymentId!),
    enabled: Boolean(pollingDeploymentId),
    refetchInterval: (q) => {
      const status = q.state.data?.status;
      if (status === "succeeded" || status === "failed") return false;
      return 2000;
    },
  });

  useEffect(() => {
    const dep = pollQuery.data;
    if (!dep || !pollingDeploymentId || dep.id !== pollingDeploymentId) return;
    if (dep.status === "succeeded" || dep.status === "failed") {
      setPollingDeploymentId(null);
      setCompletedBanner({
        deploymentId: dep.id,
        action: dep.action,
        status: dep.status,
        errorSummary: dep.error_summary,
      });
      void queryClient.invalidateQueries({ queryKey: ["app", appId] });
      void queryClient.invalidateQueries({ queryKey: ["apps"] });
      void queryClient.invalidateQueries({ queryKey: ["deployments", appId] });
      void queryClient.invalidateQueries({ queryKey: ["runtime", appId] });
      void queryClient.invalidateQueries({ queryKey: ["routes"] });
      void queryClient.invalidateQueries({ queryKey: ["overrides", appId] });
      void queryClient.invalidateQueries({ queryKey: ["secrets", appId] });
    }
  }, [pollQuery.data, pollingDeploymentId, queryClient, appId]);

  function selectTab(tabId: TabId) {
    const next = new URLSearchParams(searchParams);
    next.set("tab", tabId);
    setSearchParams(next, { replace: true });
  }

  function handleTabKeyDown(ev: KeyboardEvent<HTMLButtonElement>, index: number) {
    let nextIndex: number | null = null;
    if (ev.key === "ArrowRight") {
      nextIndex = (index + 1) % TABS.length;
    } else if (ev.key === "ArrowLeft") {
      nextIndex = (index - 1 + TABS.length) % TABS.length;
    } else if (ev.key === "Home") {
      nextIndex = 0;
    } else if (ev.key === "End") {
      nextIndex = TABS.length - 1;
    }
    if (nextIndex === null) return;
    ev.preventDefault();
    const target = TABS[nextIndex];
    selectTab(target.id);
    tabRefs.current[nextIndex]?.focus();
  }

  function handleDeploymentStarted(deploymentId: string) {
    setCompletedBanner(null);
    setPollingDeploymentId(deploymentId);
    void queryClient.invalidateQueries({ queryKey: ["deployments", appId] });
    void queryClient.invalidateQueries({ queryKey: ["app", appId] });
  }

  function handleInspectDeployment(deploymentId: string) {
    setInspectDeploymentId(deploymentId);
    selectTab("deployments");
  }

  if (appQuery.isLoading) {
    return <div className="py-12 text-center text-xs text-ink-secondary">Loading application…</div>;
  }

  if (appQuery.error != null) {
    return (
      <div className="space-y-4">
        <div className="flex items-center gap-1.5 text-xs text-ink-muted">
          <Link to="/apps" className="transition-colors hover:text-ink">
            Apps
          </Link>
          <span>/</span>
          <span className="font-mono text-ink-secondary">{appId}</span>
        </div>
        <ProblemAlert error={appQuery.error} />
      </div>
    );
  }

  const app = appQuery.data;
  if (!app) return null;

  const isDeploymentActive =
    Boolean(pollingDeploymentId) ||
    app.actual_state === "deploying" ||
    pollQuery.data?.status === "queued" ||
    pollQuery.data?.status === "running";

  return (
    <div className="space-y-5">
      <div className="space-y-2.5">
        <nav aria-label="Breadcrumb" className="flex items-center gap-1.5 text-xs text-ink-muted">
          <Link to="/apps" className="transition-colors hover:text-ink">
            Apps
          </Link>
          <span aria-hidden="true">/</span>
          <span className="font-mono text-ink-secondary">{app.app_id}</span>
        </nav>

        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0">
            <h1 className="text-lg font-semibold tracking-tight text-ink">{app.name}</h1>
            <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11px] text-ink-muted">
              <span className="uppercase">{app.source_type}</span>
              <span className="text-strong">·</span>
              <span>manifest v{app.manifest_version}</span>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <StateBadge value={app.desired_state} />
            <StateBadge value={app.actual_state} />
          </div>
        </div>
      </div>

      {pollingDeploymentId && (
        <div
          role="status"
          className="flex items-center justify-between gap-3 rounded-md border border-hairline border-l-2 border-l-[var(--status-info)] bg-subtle px-3.5 py-2.5 text-xs text-ink"
        >
          <div className="flex items-center gap-2">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--status-info)]" strokeWidth={2} />
            <span>
              Deployment <span className="ui-mono-id">{pollingDeploymentId.slice(0, 8)}</span> is{" "}
              <strong className="font-medium">{pollQuery.data?.status ?? "queued"}</strong>…
            </span>
          </div>
          <button
            type="button"
            onClick={() => handleInspectDeployment(pollingDeploymentId)}
            className="text-xs font-medium text-[var(--status-info-text)] transition-colors hover:text-ink"
          >
            Inspect
          </button>
        </div>
      )}

      {completedBanner && !pollingDeploymentId && (
        <div
          role="status"
          className={`flex flex-wrap items-center justify-between gap-3 rounded-md border border-hairline border-l-2 bg-subtle px-3.5 py-2.5 text-xs text-ink ${
            completedBanner.status === "succeeded"
              ? "border-l-[var(--status-healthy)]"
              : "border-l-[var(--status-critical)]"
          }`}
        >
          <div className="flex items-center gap-2">
            {completedBanner.status === "succeeded" ? (
              <CheckCircle2 className="h-3.5 w-3.5 text-[var(--status-healthy)]" strokeWidth={2} />
            ) : (
              <XCircle className="h-3.5 w-3.5 text-[var(--status-critical)]" strokeWidth={2} />
            )}
            <span>
              {completedBanner.action} {completedBanner.status} (
              <span className="ui-mono-id">{completedBanner.deploymentId.slice(0, 8)}</span>)
              {completedBanner.errorSummary ? `: ${completedBanner.errorSummary}` : ""}
            </span>
          </div>
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => handleInspectDeployment(completedBanner.deploymentId)}
              className="font-medium text-[var(--status-info-text)] underline-offset-2 hover:underline"
            >
              Inspect deployment
            </button>
            <button
              type="button"
              onClick={() => setCompletedBanner(null)}
              className="text-ink-muted transition-colors hover:text-ink"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      <div
        role="tablist"
        aria-label="Application sections"
        className="flex items-center gap-1 overflow-x-auto border-b border-hairline"
      >
        {TABS.map((tab, index) => {
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              ref={(el) => {
                tabRefs.current[index] = el;
              }}
              type="button"
              role="tab"
              aria-selected={isActive}
              tabIndex={isActive ? 0 : -1}
              onClick={() => selectTab(tab.id)}
              onKeyDown={(ev) => handleTabKeyDown(ev, index)}
              className={`-mb-px whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                isActive
                  ? "border-accent text-ink"
                  : "border-transparent text-ink-secondary hover:border-strong hover:text-ink"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {activeTab === "overview" && (
        <OverviewLifecycleTab
          app={app}
          isDeploymentActive={isDeploymentActive}
          onDeploymentStarted={handleDeploymentStarted}
        />
      )}
      {activeTab === "deployments" && (
        <DeploymentsTab
          app={app}
          isDeploymentActive={isDeploymentActive}
          onDeploymentStarted={handleDeploymentStarted}
          initialInspectId={inspectDeploymentId}
          onClearInitialInspect={() => setInspectDeploymentId(null)}
        />
      )}
      {activeTab === "runtime" && <RuntimeTab app={app} />}
      {activeTab === "routes" && <RoutesTab app={app} />}
      {activeTab === "ports" && <PortsTab app={app} />}
      {activeTab === "overrides" && <OverridesTab app={app} />}
      {activeTab === "secrets" && <SecretsTab app={app} />}
      {activeTab === "logs" && <LogsTab app={app} />}
      {activeTab === "backups" && <BackupsTab app={app} />}
    </div>
  );
}
