import { useEffect, useRef, useState, type RefObject } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { Activity, Archive, Boxes, FileText, Globe, LogOut, Menu, X } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { BrandMark } from "./BrandMark";
import { HostTelemetryBar } from "./HostTelemetryBar";
import { ThemeToggle } from "./ThemeToggle";

const NAV_ITEMS = [
  { to: "/apps", label: "Apps", icon: Boxes },
  { to: "/routes", label: "Routes", icon: Globe },
  { to: "/backups", label: "Backups", icon: Archive },
  { to: "/system", label: "System", icon: Activity },
  { to: "/audit-logs", label: "Audit Logs", icon: FileText },
];

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(", ");

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) => !el.hasAttribute("disabled") && el.getAttribute("aria-hidden") !== "true",
  );
}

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
            className="rounded-md p-1 text-ink-muted transition-colors duration-150 hover:bg-subtle hover:text-ink lg:hidden"
          >
            <X className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
          </button>
        )}
      </div>

      <nav className="flex-1 px-2.5 py-4" aria-label="Primary navigation">
        <div className="px-2.5 pb-2 text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
          Control Plane
        </div>
        <div className="space-y-0.5">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                onClick={onNavigate}
                className={({ isActive }) =>
                  `relative flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-[13px] font-medium transition-colors duration-150 ${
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
                      className={`h-4 w-4 shrink-0 ${isActive ? "text-accent-text" : "text-ink-muted"}`}
                      strokeWidth={1.6}
                      aria-hidden="true"
                    />
                    <span>{item.label}</span>
                  </>
                )}
              </NavLink>
            );
          })}
        </div>
      </nav>

      <div className="space-y-3 border-t border-hairline p-3">
        <div className="space-y-1.5 px-1">
          <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
            Theme
          </div>
          <ThemeToggle />
        </div>

        <div className="border-t border-hairline pt-2.5">
          <div className="mb-2 flex items-center justify-between gap-2 px-1.5 text-[11px]">
            <span className="text-ink-muted">Operator</span>
            <span className="truncate font-mono text-ink-secondary">{username}</span>
          </div>
          <button
            type="button"
            onClick={onLogout}
            className="flex w-full items-center gap-2 rounded-md border border-transparent px-2.5 py-1.5 text-xs font-medium text-ink-secondary transition-colors duration-150 hover:border-hairline hover:bg-subtle hover:text-ink"
          >
            <LogOut className="h-3.5 w-3.5 shrink-0" strokeWidth={1.6} aria-hidden="true" />
            Sign out
          </button>
        </div>
      </div>
    </>
  );
}

export function AppShell() {
  const { user, logout } = useAuth();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const openBtnRef = useRef<HTMLButtonElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const drawerPanelRef = useRef<HTMLElement>(null);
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
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        setDrawerOpen(false);
        return;
      }

      if (ev.key !== "Tab" || !drawerPanelRef.current) return;
      const focusables = getFocusableElements(drawerPanelRef.current);
      if (focusables.length === 0) {
        ev.preventDefault();
        return;
      }

      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;

      if (ev.shiftKey) {
        if (active === first || !drawerPanelRef.current.contains(active)) {
          ev.preventDefault();
          last.focus();
        }
      } else if (active === last || !drawerPanelRef.current.contains(active)) {
        ev.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drawerOpen]);

  const username = user?.username ?? "admin";

  return (
    <div className="flex min-h-screen bg-canvas text-ink">
      <aside className="hidden w-56 shrink-0 flex-col border-r border-hairline bg-surface lg:flex">
        <SidebarContent username={username} onLogout={() => void logout()} />
      </aside>

      {drawerOpen && (
        <div
          className="fixed inset-0 z-40 flex lg:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="Navigation menu"
        >
          <div
            className="fixed inset-0 bg-[var(--scrim)]"
            onClick={() => setDrawerOpen(false)}
            aria-hidden="true"
          />
          <aside
            ref={drawerPanelRef}
            className="relative z-10 flex h-full w-60 max-w-[82vw] flex-col border-r border-strong bg-surface shadow-[var(--shadow-elevated)]"
          >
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
              aria-expanded={drawerOpen}
              className="rounded-md p-1 text-ink-secondary transition-colors duration-150 hover:bg-subtle hover:text-ink"
            >
              <Menu className="h-4 w-4" strokeWidth={1.75} aria-hidden="true" />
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
            className="rounded-md p-1 text-ink-muted transition-colors duration-150 hover:bg-subtle hover:text-ink"
          >
            <LogOut className="h-4 w-4" strokeWidth={1.6} aria-hidden="true" />
          </button>
        </header>

        <HostTelemetryBar />

        <main className="mx-auto w-full max-w-[1200px] flex-1 px-5 py-5 lg:px-7 lg:py-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
