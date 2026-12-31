import { useEffect, useRef, useState, type RefObject } from "react";
import { Link, NavLink, Outlet } from "react-router-dom";
import {
  Activity,
  Archive,
  Boxes,
  FileText,
  Globe,
  LogOut,
  Menu,
  Monitor,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Sun,
  X,
} from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { useTheme, type ThemePreference } from "../theme/ThemeContext";
import { BrandMark } from "./BrandMark";
import { HostTelemetryBar } from "./HostTelemetryBar";
import { ThemeToggle } from "./ThemeToggle";

const NAV_ITEMS = [
  { to: "/apps", label: "Apps", icon: Boxes },
  { to: "/routes", label: "Networking", icon: Globe },
  { to: "/backups", label: "Backups", icon: Archive },
  { to: "/system", label: "System", icon: Activity },
  { to: "/audit-logs", label: "Audit Trail", icon: FileText },
];

const THEME_ORDER: ThemePreference[] = ["system", "light", "dark"];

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

function CollapsedThemeButton() {
  const { preference, setPreference } = useTheme();
  const nextPref = THEME_ORDER[(THEME_ORDER.indexOf(preference) + 1) % THEME_ORDER.length];
  const Icon = preference === "light" ? Sun : preference === "dark" ? Moon : Monitor;

  return (
    <button
      type="button"
      onClick={() => setPreference(nextPref)}
      aria-label={`Cycle theme (current: ${preference})`}
      title={`Theme: ${preference} (click for ${nextPref})`}
      className="mx-auto flex h-8 w-8 items-center justify-center rounded-md border border-transparent text-ink-secondary transition-colors duration-150 hover:border-hairline hover:bg-subtle hover:text-ink"
    >
      <Icon className="h-4 w-4 shrink-0" strokeWidth={1.6} aria-hidden="true" />
    </button>
  );
}

function SidebarContent({
  username,
  onLogout,
  onNavigate,
  closeButtonRef,
  collapsed = false,
  onToggleCollapse,
}: {
  username: string;
  onLogout: () => void;
  onNavigate?: () => void;
  closeButtonRef?: RefObject<HTMLButtonElement>;
  collapsed?: boolean;
  onToggleCollapse?: () => void;
}) {
  return (
    <>
      <div
        className={`flex h-10 shrink-0 items-center border-b border-hairline ${
          collapsed ? "justify-center px-2" : "justify-between px-4"
        }`}
      >
        <Link
          to="/"
          onClick={onNavigate}
          aria-label="Lovshik Hub overview"
          title={collapsed ? "Lovshik Hub — Overview" : undefined}
          className="flex min-w-0 items-center gap-2 text-ink transition-colors duration-150 hover:text-accent-text"
        >
          <BrandMark className="h-4 w-4 shrink-0 text-ink-secondary" />
          {!collapsed && (
            <span className="truncate text-[13px] font-semibold tracking-tight">Lovshik Hub</span>
          )}
        </Link>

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

        {!onNavigate && onToggleCollapse && !collapsed && (
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label="Collapse sidebar"
            aria-expanded={true}
            title="Collapse sidebar"
            className="hidden rounded-md p-1 text-ink-muted transition-colors duration-150 hover:bg-subtle hover:text-ink lg:inline-flex"
          >
            <PanelLeftClose className="h-3.5 w-3.5" strokeWidth={1.65} aria-hidden="true" />
          </button>
        )}
      </div>

      <nav className={`flex-1 py-4 ${collapsed ? "px-2" : "px-2.5"}`} aria-label="Primary navigation">
        {!collapsed && (
          <div className="px-2.5 pb-2 text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
            Control Plane
          </div>
        )}
        <div className="space-y-0.5">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                onClick={onNavigate}
                title={collapsed ? item.label : undefined}
                aria-label={collapsed ? item.label : undefined}
                className={({ isActive }) =>
                  `relative flex items-center rounded-md text-[13px] font-medium transition-colors duration-150 ${
                    collapsed ? "justify-center px-2 py-2" : "gap-2.5 px-2.5 py-1.5"
                  } ${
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
                    {!collapsed && <span className="truncate">{item.label}</span>}
                  </>
                )}
              </NavLink>
            );
          })}
        </div>
      </nav>

      <div className={`border-t border-hairline ${collapsed ? "space-y-2 p-2" : "space-y-3 p-3"}`}>
        {onToggleCollapse && collapsed && (
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label="Expand sidebar"
            aria-expanded={false}
            title="Expand sidebar"
            className="mx-auto hidden h-8 w-8 items-center justify-center rounded-md border border-transparent text-ink-secondary transition-colors duration-150 hover:border-hairline hover:bg-subtle hover:text-ink lg:flex"
          >
            <PanelLeftOpen className="h-4 w-4 shrink-0" strokeWidth={1.6} aria-hidden="true" />
          </button>
        )}

        {collapsed ? (
          <CollapsedThemeButton />
        ) : (
          <div className="space-y-1.5 px-1">
            <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-muted">
              Theme
            </div>
            <ThemeToggle />
          </div>
        )}

        <div className={`border-t border-hairline ${collapsed ? "pt-2" : "pt-2.5"}`}>
          {!collapsed && (
            <div className="mb-2 flex items-center justify-between gap-2 px-1.5 text-[11px]">
              <span className="text-ink-muted">Operator</span>
              <span className="truncate font-mono text-ink-secondary">{username}</span>
            </div>
          )}
          <button
            type="button"
            onClick={onLogout}
            aria-label={collapsed ? "Sign out" : undefined}
            title={collapsed ? `Sign out (${username})` : undefined}
            className={`flex items-center rounded-md border border-transparent text-xs font-medium text-ink-secondary transition-colors duration-150 hover:border-hairline hover:bg-subtle hover:text-ink ${
              collapsed ? "mx-auto h-8 w-8 justify-center" : "w-full gap-2 px-2.5 py-1.5"
            }`}
          >
            <LogOut className="h-3.5 w-3.5 shrink-0" strokeWidth={1.6} aria-hidden="true" />
            {!collapsed && <span>Sign out</span>}
          </button>
        </div>
      </div>
    </>
  );
}

export function AppShell() {
  const { user, logout } = useAuth();
  const [drawerOpen, setDrawerOpen] = useState(false);
  // Kept strictly in memory so hub_theme remains the sole persisted localStorage key.
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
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
      <aside
        data-testid="desktop-sidebar"
        data-collapsed={sidebarCollapsed ? "true" : "false"}
        className={`hidden shrink-0 flex-col border-r border-hairline bg-surface transition-[width] duration-150 lg:flex ${
          sidebarCollapsed ? "w-14" : "w-56"
        }`}
      >
        <SidebarContent
          username={username}
          onLogout={() => void logout()}
          collapsed={sidebarCollapsed}
          onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
        />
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
            <Link
              to="/"
              className="flex items-center gap-2 text-ink transition-colors duration-150 hover:text-accent-text"
            >
              <BrandMark className="h-4 w-4 text-ink-secondary" />
              <span className="text-[13px] font-semibold tracking-tight">Lovshik Hub</span>
            </Link>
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

        <main className="mx-auto w-full max-w-[1280px] flex-1 px-5 py-6 lg:px-8 lg:py-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
