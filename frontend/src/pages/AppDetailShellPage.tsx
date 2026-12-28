import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CheckCircle2, Loader2, XCircle } from "lucide-react";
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
    return <div className="py-12 text-center text-sm text-slate-400">Loading application…</div>;
  }

  if (appQuery.error != null) {
    return (
      <div className="space-y-4">
        <Link
          to="/apps"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-slate-200"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Apps
        </Link>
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
    <div className="space-y-6">
      <div className="space-y-3">
        <Link
          to="/apps"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-slate-200"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Apps
        </Link>

        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">{app.name}</h1>
            <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-xs text-slate-400">
              <span>{app.app_id}</span>
              <span className="text-slate-700">•</span>
              <span className="uppercase">{app.source_type}</span>
              <span className="text-slate-700">•</span>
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
          className="flex items-center justify-between gap-3 rounded-lg border border-sky-500/40 bg-sky-950/40 px-4 py-2.5 text-xs text-sky-200"
        >
          <div className="flex items-center gap-2">
            <Loader2 className="h-4 w-4 animate-spin text-sky-400" />
            <span>
              Deployment <span className="font-mono">{pollingDeploymentId.slice(0, 8)}</span> is{" "}
              <strong>{pollQuery.data?.status ?? "queued"}</strong>…
            </span>
          </div>
          <button
            type="button"
            onClick={() => handleInspectDeployment(pollingDeploymentId)}
            className="font-medium text-sky-300 hover:text-sky-200"
          >
            Inspect
          </button>
        </div>
      )}

      {completedBanner && !pollingDeploymentId && (
        <div
          role="status"
          className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-4 py-2.5 text-xs ${
            completedBanner.status === "succeeded"
              ? "border-emerald-500/40 bg-emerald-950/30 text-emerald-200"
              : "border-rose-500/40 bg-rose-950/40 text-rose-200"
          }`}
        >
          <div className="flex items-center gap-2">
            {completedBanner.status === "succeeded" ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            ) : (
              <XCircle className="h-4 w-4 text-rose-400" />
            )}
            <span>
              {completedBanner.action} {completedBanner.status} (
              <span className="font-mono">{completedBanner.deploymentId.slice(0, 8)}</span>)
              {completedBanner.errorSummary ? `: ${completedBanner.errorSummary}` : ""}
            </span>
          </div>
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => handleInspectDeployment(completedBanner.deploymentId)}
              className="font-medium underline"
            >
              Inspect deployment
            </button>
            <button
              type="button"
              onClick={() => setCompletedBanner(null)}
              className="opacity-70 hover:opacity-100"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      <div className="border-b border-slate-800">
        <nav className="-mb-px flex gap-1 overflow-x-auto" aria-label="Application sections">
          {TABS.map((tab) => {
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                aria-selected={isActive}
                onClick={() => selectTab(tab.id)}
                className={`whitespace-nowrap border-b-2 px-3.5 py-2.5 text-xs font-medium transition ${
                  isActive
                    ? "border-sky-400 text-sky-300"
                    : "border-transparent text-slate-400 hover:border-slate-700 hover:text-slate-200"
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </nav>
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
