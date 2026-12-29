import { useEffect, useRef, useState, type RefObject } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { Activity, Archive, Boxes, FileText, Globe, LogOut, Menu, X } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { BrandMark } from "./BrandMark";
import { HostTelemetryBar } from "./HostTelemetryBar";

const NAV_ITEMS = [
  { to: "/apps", label: "Apps", icon: Boxes },
  { to: "/routes", label: "Routes", icon: Globe },
  { to: "/backups", label: "Backups", icon: Archive },
  { to: "/system", label: "System", icon: Activity },
  { to: "/audit-logs", label: "Audit Logs", icon: FileText },
];

function SidebarContent({
  username,
  onLogout,
  onNavigate,
  closeButtonRef,
}: {
  username: string;
  onLogout: () => void;
  onNavigate?: () => void;
  closeButtonRef?: RefObject<HTMLButtonElement>;
}) {
  return (
    <>
      <div className="flex h-10 shrink-0 items-center justify-between border-b border-hairline px-4">
        <div className="flex items-center gap-2 text-ink">
          <BrandMark className="h-4 w-4 text-ink-secondary" />
          <span className="text-[13px] font-semibold tracking-tight">Lovshik Hub</span>
        </div>
        {onNavigate && (
          <button
            ref={closeButtonRef}
            type="button"
            onClick={onNavigate}
            aria-label="Close navigation"
            className="rounded-md p-1 text-ink-muted transition-colors hover:bg-subtle hover:text-ink lg:hidden"
          >
            <X className="h-4 w-4" strokeWidth={1.75} />
          </button>
        )}
      </div>

      <nav className="flex-1 space-y-0.5 px-2 py-3" aria-label="Primary navigation">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              onClick={onNavigate}
              className={({ isActive }) =>
                `relative flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-[13px] font-medium transition-colors ${
                  isActive
                    ? "bg-subtle text-ink"
                    : "text-ink-secondary hover:bg-subtle hover:text-ink"
                }`
              }
            >
              {({ isActive }) => (
                <>
                  {isActive && (
                    <span
                      className="absolute bottom-1 left-0 top-1 w-0.5 rounded-r bg-accent"
                      aria-hidden="true"
                    />
                  )}
                  <Icon
                    className={`h-4 w-4 shrink-0 ${isActive ? "text-ink" : "text-ink-muted"}`}
                    strokeWidth={1.65}
                  />
                  <span>{item.label}</span>
                </>
              )}
            </NavLink>
          );
        })}
      </nav>

      <div className="border-t border-hairline p-3">
        <div className="mb-2 flex items-center justify-between px-1.5 text-[11px] text-ink-muted">
          <span>Operator</span>
          <span className="truncate font-mono text-ink-secondary">{username}</span>
        </div>
        <button
          type="button"
          onClick={onLogout}
          className="flex w-full items-center gap-2 rounded-md border border-transparent px-2.5 py-1.5 text-xs font-medium text-ink-secondary transition-colors hover:border-hairline hover:bg-subtle hover:text-ink"
        >
          <LogOut className="h-3.5 w-3.5" strokeWidth={1.65} />
          Sign out
        </button>
      </div>
    </>
  );
}

export function AppShell() {
  const { user, logout } = useAuth();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const openBtnRef = useRef<HTMLButtonElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const wasOpenRef = useRef(false);

  useEffect(() => {
    if (drawerOpen) {
      wasOpenRef.current = true;
      closeBtnRef.current?.focus();
    } else if (wasOpenRef.current) {
      wasOpenRef.current = false;
      openBtnRef.current?.focus();
    }
  }, [drawerOpen]);

  useEffect(() => {
    if (!drawerOpen) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setDrawerOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawerOpen]);

  const username = user?.username ?? "admin";

  return (
    <div className="flex min-h-screen bg-canvas text-ink">
      <aside className="hidden w-56 shrink-0 flex-col border-r border-hairline bg-surface lg:flex">
        <SidebarContent username={username} onLogout={() => void logout()} />
      </aside>

      {drawerOpen && (
        <div className="fixed inset-0 z-40 flex lg:hidden" role="dialog" aria-modal="true" aria-label="Navigation menu">
          <div
            className="fixed inset-0 bg-black/65"
            onClick={() => setDrawerOpen(false)}
            aria-hidden="true"
          />
          <aside className="relative z-10 flex h-full w-56 max-w-[80vw] flex-col border-r border-strong bg-surface">
            <SidebarContent
              username={username}
              onLogout={() => void logout()}
              onNavigate={() => setDrawerOpen(false)}
              closeButtonRef={closeBtnRef}
            />
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-10 shrink-0 items-center justify-between border-b border-hairline bg-surface px-4 lg:hidden">
          <div className="flex items-center gap-2.5">
            <button
              ref={openBtnRef}
              type="button"
              onClick={() => setDrawerOpen(true)}
              aria-label="Open navigation"
              className="rounded-md p-1 text-ink-secondary transition-colors hover:bg-subtle hover:text-ink"
            >
              <Menu className="h-4 w-4" strokeWidth={1.75} />
            </button>
            <div className="flex items-center gap-2 text-ink">
              <BrandMark className="h-4 w-4 text-ink-secondary" />
              <span className="text-[13px] font-semibold tracking-tight">Lovshik Hub</span>
            </div>
          </div>
          <button
            type="button"
            onClick={() => void logout()}
            aria-label="Sign out"
            className="rounded-md p-1 text-ink-muted transition-colors hover:bg-subtle hover:text-ink"
          >
            <LogOut className="h-4 w-4" strokeWidth={1.65} />
          </button>
        </header>

        <HostTelemetryBar />

        <main className="mx-auto w-full max-w-6xl flex-1 px-5 py-5 lg:px-7 lg:py-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
