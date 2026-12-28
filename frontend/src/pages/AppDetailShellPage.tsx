import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { appsApi } from "../api/endpoints";
import { ProblemAlert } from "../components/ProblemAlert";
import { StateBadge } from "../components/StateBadge";

const TABS = [
  "Overview",
  "Deployments",
  "Runtime",
  "Routes",
  "Ports",
  "Overrides",
  "Secrets",
] as const;

type TabName = (typeof TABS)[number];

export function AppDetailShellPage() {
  const { appId = "" } = useParams();
  const [activeTab, setActiveTab] = useState<TabName>("Overview");

  const query = useQuery({
    queryKey: ["app", appId],
    queryFn: () => appsApi.get(appId),
    enabled: Boolean(appId),
  });

  if (query.isLoading) {
    return <div className="py-12 text-center text-sm text-slate-400">Loading application…</div>;
  }

  if (query.error != null) {
    return (
      <div className="space-y-4">
        <Link
          to="/apps"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-slate-200"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          Back to Apps
        </Link>
        <ProblemAlert error={query.error} />
      </div>
    );
  }

  const app = query.data;
  if (!app) return null;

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

      <div className="border-b border-slate-800">
        <nav className="-mb-px flex gap-1 overflow-x-auto" aria-label="Application sections">
          {TABS.map((tab) => {
            const isActive = activeTab === tab;
            return (
              <button
                key={tab}
                type="button"
                onClick={() => setActiveTab(tab)}
                className={`whitespace-nowrap border-b-2 px-3.5 py-2.5 text-xs font-medium transition ${
                  isActive
                    ? "border-sky-400 text-sky-300"
                    : "border-transparent text-slate-400 hover:border-slate-700 hover:text-slate-200"
                }`}
              >
                {tab}
              </button>
            );
          })}
        </nav>
      </div>

      {activeTab === "Overview" ? (
        <div className="grid gap-4 rounded-xl border border-slate-800 bg-slate-900/60 p-5 sm:grid-cols-2">
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Source URL
            </div>
            <div className="mt-1 break-all font-mono text-xs text-slate-200">{app.source_url}</div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Source Ref
            </div>
            <div className="mt-1 font-mono text-xs text-slate-200">{app.source_ref}</div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Ingress Subdomain
            </div>
            <div className="mt-1 font-mono text-xs text-slate-200">
              {app.subdomain ?? "Not set"} ({app.routing_enabled ? "enabled" : "disabled"})
            </div>
          </div>
          <div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
              Description
            </div>
            <div className="mt-1 text-xs text-slate-300">
              {app.description ?? "No description provided."}
            </div>
          </div>
        </div>
      ) : (
        <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 px-6 py-12 text-center">
          <h2 className="text-sm font-semibold text-slate-200">{activeTab}</h2>
          <p className="mt-1 text-xs text-slate-400">
            Operational controls for {activeTab.toLowerCase()} are scheduled for M3-T4.
          </p>
        </div>
      )}
    </div>
  );
}
