import { NavLink, Outlet } from "react-router-dom";
import { Activity, Archive, Boxes, FileText, Globe, LogOut, Server } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { HostTelemetryBar } from "./HostTelemetryBar";

const NAV_ITEMS = [
  { to: "/apps", label: "Apps", icon: Boxes },
  { to: "/routes", label: "Routes", icon: Globe },
  { to: "/backups", label: "Backups", icon: Archive },
  { to: "/system", label: "System", icon: Activity },
  { to: "/audit-logs", label: "Audit Logs", icon: FileText },
];

export function AppShell() {
  const { user, logout } = useAuth();

  return (
    <div className="flex min-h-screen bg-slate-950 text-slate-100">
      <aside className="hidden w-56 shrink-0 flex-col border-r border-slate-800 bg-slate-900/70 md:flex">
        <div className="flex items-center gap-2.5 border-b border-slate-800 px-4 py-4">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
            <Server className="h-4 w-4" />
          </div>
          <div>
            <div className="text-sm font-semibold tracking-tight text-slate-100">Lovshik Hub</div>
            <div className="text-[11px] text-slate-400">Control Plane</div>
          </div>
        </div>
        <nav className="flex-1 space-y-1 p-3" aria-label="Primary navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  `flex items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium transition ${
                    isActive
                      ? "bg-sky-500/15 text-sky-300"
                      : "text-slate-300 hover:bg-slate-800/70 hover:text-slate-100"
                  }`
                }
              >
                <Icon className="h-4 w-4" />
                {item.label}
              </NavLink>
            );
          })}
        </nav>
        <div className="border-t border-slate-800 p-3">
          <div className="mb-2 px-2 text-xs text-slate-400">
            Signed in as{" "}
            <span className="font-medium text-slate-200">{user?.username ?? "admin"}</span>
          </div>
          <button
            type="button"
            onClick={() => void logout()}
            className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-xs font-medium text-slate-300 transition hover:bg-slate-800 hover:text-slate-100"
          >
            <LogOut className="h-3.5 w-3.5" />
            Sign out
          </button>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between border-b border-slate-800 bg-slate-900/60 px-4 py-3 md:hidden">
          <div className="flex items-center gap-2 text-sm font-semibold">
            <Server className="h-4 w-4 text-sky-400" />
            Lovshik Hub
          </div>
          <nav className="flex items-center gap-2">
            {NAV_ITEMS.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                className={({ isActive }) =>
                  `rounded px-2 py-1 text-xs font-medium ${
                    isActive ? "bg-sky-500/15 text-sky-300" : "text-slate-300"
                  }`
                }
              >
                {item.label}
              </NavLink>
            ))}
            <button
              type="button"
              onClick={() => void logout()}
              aria-label="Sign out"
              className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </nav>
        </header>

        <HostTelemetryBar />

        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6 lg:px-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
