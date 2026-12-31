import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { appsApi, deploymentsApi } from "../api/endpoints";
import { Banner } from "../components/Banner";
import { ProblemAlert } from "../components/ProblemAlert";
import { Skeleton, SkeletonBar, SkeletonRows } from "../components/Skeleton";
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
import { SubSectionTabs } from "./app-detail/SubSectionTabs";

const SECTIONS = [
  { id: "overview", label: "Overview" },
  { id: "deployments", label: "Deployments" },
  { id: "configuration", label: "Configuration" },
  { id: "networking", label: "Networking" },
  { id: "logs", label: "Logs" },
  { id: "backups", label: "Backups" },
] as const;

type SectionId = (typeof SECTIONS)[number]["id"];
type ConfigSubTab = "overrides" | "secrets";
type NetworkSubTab = "routes" | "ports";
type LegacyTabId =
  | "overview"
  | "runtime"
  | "deployments"
  | "overrides"
  | "secrets"
  | "routes"
  | "ports"
  | "logs"
  | "backups";

const CONFIG_SUB_TABS = [
  { id: "overrides", label: "Overrides" },
  { id: "secrets", label: "Secrets" },
] as const;

const NETWORK_SUB_TABS = [
  { id: "routes", label: "Routes" },
  { id: "ports", label: "Ports" },
] as const;

function resolveWorkspaceState(raw: string | null): {
  section: SectionId;
  configSubTab: ConfigSubTab;
  networkSubTab: NetworkSubTab;
  focusRuntime: boolean;
} {
  switch (raw) {
    case "runtime":
      return { section: "overview", configSubTab: "overrides", networkSubTab: "routes", focusRuntime: true };
    case "deployments":
      return { section: "deployments", configSubTab: "overrides", networkSubTab: "routes", focusRuntime: false };
    case "overrides":
      return { section: "configuration", configSubTab: "overrides", networkSubTab: "routes", focusRuntime: false };
    case "secrets":
      return { section: "configuration", configSubTab: "secrets", networkSubTab: "routes", focusRuntime: false };
    case "routes":
      return { section: "networking", configSubTab: "overrides", networkSubTab: "routes", focusRuntime: false };
    case "ports":
      return { section: "networking", configSubTab: "overrides", networkSubTab: "ports", focusRuntime: false };
    case "logs":
      return { section: "logs", configSubTab: "overrides", networkSubTab: "routes", focusRuntime: false };
    case "backups":
      return { section: "backups", configSubTab: "overrides", networkSubTab: "routes", focusRuntime: false };
    default:
      return { section: "overview", configSubTab: "overrides", networkSubTab: "routes", focusRuntime: false };
  }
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

  const rawTab = searchParams.get("tab");
  const resolved = resolveWorkspaceState(rawTab);
  const activeSection = resolved.section;

  const [lastConfigSubTab, setLastConfigSubTab] = useState<ConfigSubTab>("overrides");
  const [lastNetworkSubTab, setLastNetworkSubTab] = useState<NetworkSubTab>("routes");
  const [pollingDeploymentId, setPollingDeploymentId] = useState<string | null>(null);
  const [completedBanner, setCompletedBanner] = useState<CompletedBanner | null>(null);
  const [inspectDeploymentId, setInspectDeploymentId] = useState<string | null>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const runtimeSectionRef = useRef<HTMLElement | null>(null);

  const activeConfigSubTab: ConfigSubTab =
    rawTab === "overrides" || rawTab === "secrets" ? rawTab : lastConfigSubTab;
  const activeNetworkSubTab: NetworkSubTab =
    rawTab === "routes" || rawTab === "ports" ? rawTab : lastNetworkSubTab;

  useEffect(() => {
    if (rawTab === "overrides" || rawTab === "secrets") setLastConfigSubTab(rawTab);
    if (rawTab === "routes" || rawTab === "ports") setLastNetworkSubTab(rawTab);
  }, [rawTab]);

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

  // Deep-link ?tab=runtime focuses & scrolls to the inline Live Runtime section inside Overview.
  useEffect(() => {
    if (!resolved.focusRuntime || !appQuery.data || !runtimeSectionRef.current) return;
    const el = runtimeSectionRef.current;
    const prefersReduced =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ behavior: prefersReduced ? "auto" : "smooth", block: "start" });
    }
    el.focus({ preventScroll: true });
  }, [resolved.focusRuntime, appQuery.data]);

  function setCanonicalTab(tabId: LegacyTabId) {
    const next = new URLSearchParams(searchParams);
    next.set("tab", tabId);
    setSearchParams(next, { replace: true });
  }

  function selectSection(sectionId: SectionId) {
    if (sectionId === "configuration") {
      setCanonicalTab(lastConfigSubTab);
      return;
    }
    if (sectionId === "networking") {
      setCanonicalTab(lastNetworkSubTab);
      return;
    }
    setCanonicalTab(sectionId);
  }

  function handleTabKeyDown(ev: KeyboardEvent<HTMLButtonElement>, index: number) {
    let nextIndex: number | null = null;
    if (ev.key === "ArrowRight") nextIndex = (index + 1) % SECTIONS.length;
    else if (ev.key === "ArrowLeft") nextIndex = (index - 1 + SECTIONS.length) % SECTIONS.length;
    else if (ev.key === "Home") nextIndex = 0;
    else if (ev.key === "End") nextIndex = SECTIONS.length - 1;
    if (nextIndex === null) return;
    ev.preventDefault();
    selectSection(SECTIONS[nextIndex].id);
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
    setCanonicalTab("deployments");
  }

  if (appQuery.isLoading) {
    return (
      <div className="space-y-5" role="status" aria-label="Loading application">
        <div className="space-y-2.5">
          <Skeleton className="h-3 w-28" />
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-3 w-36" />
        </div>
        <SkeletonBar className="h-9 w-full" />
        <div className="grid gap-4 lg:grid-cols-2">
          <SkeletonBar className="h-48 w-full" />
          <SkeletonBar className="h-48 w-full" />
        </div>
        <div className="ui-panel overflow-hidden">
          <SkeletonRows rows={3} columns={4} />
        </div>
      </div>
    );
  }

  if (appQuery.error != null) {
    return (
      <div className="space-y-4">
        <div className="flex items-center gap-1.5 text-xs text-ink-muted">
          <Link to="/apps" className="transition-colors hover:text-ink">
            Apps
          </Link>
          <span aria-hidden="true">/</span>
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

  const panelId = `workspace-panel-${activeSection}`;
  const activeTabButtonId = `workspace-tab-${activeSection}`;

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
            <h1 className="text-lg font-semibold leading-6 tracking-[-0.015em] text-ink">
              {app.name}
            </h1>
            <div className="mt-1 flex flex-wrap items-center gap-2 font-mono text-[11px] text-ink-muted">
              <span className="uppercase">{app.source_type}</span>
              <span className="text-strong" aria-hidden="true">
                ·
              </span>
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
        <Banner
          tone="info"
          role="status"
          action={
            <button
              type="button"
              onClick={() => handleInspectDeployment(pollingDeploymentId)}
              className="text-xs font-medium text-accent-text transition-colors hover:text-ink"
            >
              Inspect
            </button>
          }
        >
          <span className="inline-flex items-center gap-2 text-ink">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--status-info)]" strokeWidth={2} aria-hidden="true" />
            <span>
              Deployment <span className="ui-mono-id">{pollingDeploymentId.slice(0, 8)}</span> is{" "}
              <strong className="font-medium">{pollQuery.data?.status ?? "queued"}</strong>…
            </span>
          </span>
        </Banner>
      )}

      {completedBanner && !pollingDeploymentId && (
        <Banner
          tone={completedBanner.status === "succeeded" ? "healthy" : "critical"}
          role="status"
          onDismiss={() => setCompletedBanner(null)}
          action={
            <button
              type="button"
              onClick={() => handleInspectDeployment(completedBanner.deploymentId)}
              className="whitespace-nowrap text-xs font-medium text-accent-text transition-colors hover:text-ink"
            >
              Inspect deployment
            </button>
          }
        >
          <span className="text-ink">
            {completedBanner.action} {completedBanner.status} (
            <span className="ui-mono-id">{completedBanner.deploymentId.slice(0, 8)}</span>)
            {completedBanner.errorSummary ? `: ${completedBanner.errorSummary}` : ""}
          </span>
        </Banner>
      )}

      <div
        role="tablist"
        aria-label="Application sections"
        className="flex items-center gap-1 overflow-x-auto overflow-y-hidden shadow-[inset_0_-1px_0_var(--border-hairline)]"
      >
        {SECTIONS.map((section, index) => {
          const isActive = activeSection === section.id;
          return (
            <button
              key={section.id}
              id={`workspace-tab-${section.id}`}
              ref={(el) => {
                tabRefs.current[index] = el;
              }}
              type="button"
              role="tab"
              aria-selected={isActive}
              aria-controls={`workspace-panel-${section.id}`}
              tabIndex={isActive ? 0 : -1}
              onClick={() => selectSection(section.id)}
              onKeyDown={(ev) => handleTabKeyDown(ev, index)}
              className={`whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors ${
                isActive
                  ? "border-accent text-ink"
                  : "border-transparent text-ink-secondary hover:border-strong hover:text-ink"
              }`}
            >
              {section.label}
            </button>
          );
        })}
      </div>

      <div
        id={panelId}
        role="tabpanel"
        aria-labelledby={activeTabButtonId}
        className="space-y-5"
      >
        {activeSection === "overview" && (
          <OverviewLifecycleTab
            app={app}
            isDeploymentActive={isDeploymentActive}
            onDeploymentStarted={handleDeploymentStarted}
            runtimeSlot={
              <section
                id="runtime"
                ref={runtimeSectionRef}
                tabIndex={-1}
                aria-label="Live Runtime"
                className="scroll-mt-4 outline-none"
              >
                <RuntimeTab app={app} />
              </section>
            }
          />
        )}

        {activeSection === "deployments" && (
          <DeploymentsTab
            app={app}
            isDeploymentActive={isDeploymentActive}
            onDeploymentStarted={handleDeploymentStarted}
            initialInspectId={inspectDeploymentId}
            onClearInitialInspect={() => setInspectDeploymentId(null)}
          />
        )}

        {activeSection === "configuration" && (
          <div className="space-y-4">
            <SubSectionTabs
              ariaLabel="Configuration sections"
              items={CONFIG_SUB_TABS}
              activeId={activeConfigSubTab}
              onSelect={(id) => {
                setLastConfigSubTab(id);
                setCanonicalTab(id);
              }}
              panelId="config-subpanel"
            />
            <div id="config-subpanel" role="tabpanel" aria-labelledby={`subtab-${activeConfigSubTab}`}>
              {activeConfigSubTab === "overrides" ? (
                <OverridesTab app={app} />
              ) : (
                <SecretsTab app={app} />
              )}
            </div>
          </div>
        )}

        {activeSection === "networking" && (
          <div className="space-y-4">
            <SubSectionTabs
              ariaLabel="Networking sections"
              items={NETWORK_SUB_TABS}
              activeId={activeNetworkSubTab}
              onSelect={(id) => {
                setLastNetworkSubTab(id);
                setCanonicalTab(id);
              }}
              panelId="network-subpanel"
            />
            <div id="network-subpanel" role="tabpanel" aria-labelledby={`subtab-${activeNetworkSubTab}`}>
              {activeNetworkSubTab === "routes" ? (
                <RoutesTab app={app} />
              ) : (
                <PortsTab app={app} />
              )}
            </div>
          </div>
        )}

        {activeSection === "logs" && <LogsTab app={app} />}
        {activeSection === "backups" && <BackupsTab app={app} />}
      </div>
    </div>
  );
}
