import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext";
import { RequireAuth } from "../auth/RequireAuth";
import { ThemeToggle } from "../components/ThemeToggle";
import { THEME_STORAGE_KEY, ThemeProvider, useTheme } from "../theme/ThemeContext";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

function installMatchMedia(initialLight: boolean) {
  let matchesLight = initialLight;
  const listeners = new Set<(ev: MediaQueryListEvent) => void>();

  const mock = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes("light") ? matchesLight : !matchesLight,
    media: query,
    onchange: null,
    addEventListener: (_event: string, cb: (ev: MediaQueryListEvent) => void) => {
      listeners.add(cb);
    },
    removeEventListener: (_event: string, cb: (ev: MediaQueryListEvent) => void) => {
      listeners.delete(cb);
    },
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  }));

  Object.defineProperty(window, "matchMedia", {
    writable: true,
    configurable: true,
    value: mock,
  });

  return {
    setLight(nextLight: boolean) {
      matchesLight = nextLight;
      const ev = { matches: nextLight, media: "(prefers-color-scheme: light)" } as MediaQueryListEvent;
      for (const cb of listeners) cb(ev);
    },
  };
}

function ThemeProbe() {
  const { preference, resolvedTheme } = useTheme();
  return (
    <div>
      <span data-testid="pref">{preference}</span>
      <span data-testid="resolved">{resolvedTheme}</span>
      <ThemeToggle />
    </div>
  );
}

describe("P1 Theme Infrastructure (D1 Option A)", () => {
  const origMatchMedia = window.matchMedia;

  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    document.documentElement.removeAttribute("data-theme");
    document.documentElement.removeAttribute("data-theme-mode");
    document.documentElement.style.colorScheme = "";
  });

  afterEach(() => {
    vi.restoreAllMocks();
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: origMatchMedia,
    });
  });

  it("detects system preference on first visit and updates live when OS theme changes", () => {
    const mm = installMatchMedia(false);
    render(
      <ThemeProvider>
        <ThemeProbe />
      </ThemeProvider>,
    );

    expect(screen.getByTestId("pref")).toHaveTextContent("system");
    expect(screen.getByTestId("resolved")).toHaveTextContent("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(document.documentElement.style.colorScheme).toBe("dark");

    act(() => mm.setLight(true));
    expect(screen.getByTestId("resolved")).toHaveTextContent("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(document.documentElement.style.colorScheme).toBe("light");
  });

  it("switches themes via ThemeToggle, supports keyboard navigation, and persists strictly hub_theme", async () => {
    const mm = installMatchMedia(true);
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");
    const ssSpy = vi.spyOn(window.sessionStorage, "setItem");
    const user = userEvent.setup();

    render(
      <ThemeProvider>
        <ThemeProbe />
      </ThemeProvider>,
    );

    const lightRadio = screen.getByRole("radio", { name: "Light" });
    const darkRadio = screen.getByRole("radio", { name: "Dark" });
    const systemRadio = screen.getByRole("radio", { name: "System" });

    await user.click(darkRadio);
    expect(darkRadio).toHaveAttribute("aria-checked", "true");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");

    // OS changing while explicit preference is active must NOT override it.
    act(() => mm.setLight(true));
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

    // Keyboard roving: ArrowRight wraps Dark -> System, then System -> Light.
    darkRadio.focus();
    await user.keyboard("{ArrowRight}");
    expect(systemRadio).toHaveFocus();
    expect(systemRadio).toHaveAttribute("aria-checked", "true");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");

    await user.keyboard("{ArrowRight}");
    expect(lightRadio).toHaveFocus();
    expect(lightRadio).toHaveAttribute("aria-checked", "true");
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");

    await user.keyboard("{Home}");
    expect(systemRadio).toHaveFocus();
    await user.keyboard("{End}");
    expect(darkRadio).toHaveFocus();

    // Every localStorage write must be strictly key === "hub_theme".
    expect(setItemSpy).toHaveBeenCalled();
    for (const [key] of setItemSpy.mock.calls) {
      expect(key).toBe(THEME_STORAGE_KEY);
    }
    expect(ssSpy).not.toHaveBeenCalled();
  });

  it("rejects invalid persisted theme values and falls back to system", () => {
    installMatchMedia(true);
    window.localStorage.setItem(THEME_STORAGE_KEY, "neon-purple");
    render(
      <ThemeProvider>
        <ThemeProbe />
      </ThemeProvider>,
    );

    expect(screen.getByTestId("pref")).toHaveTextContent("system");
    expect(screen.getByTestId("resolved")).toHaveTextContent("light");
    expect(document.documentElement.getAttribute("data-theme-mode")).toBe("system");
  });

  it("gracefully falls back to in-memory state when localStorage throws", async () => {
    installMatchMedia(false);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("Blocked", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("Quota exceeded", "QuotaExceededError");
    });
    const user = userEvent.setup();

    render(
      <ThemeProvider>
        <ThemeProbe />
      </ThemeProvider>,
    );

    expect(screen.getByTestId("pref")).toHaveTextContent("system");
    expect(screen.getByTestId("resolved")).toHaveTextContent("dark");

    await user.click(screen.getByRole("radio", { name: "Light" }));
    expect(screen.getByTestId("pref")).toHaveTextContent("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("throws when useTheme is called outside ThemeProvider", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    expect(() => render(<ThemeProbe />)).toThrow("useTheme must be used inside ThemeProvider.");
    spy.mockRestore();
  });

  it("RequireAuth loading screen uses semantic theme tokens instead of legacy slate classes", () => {
    vi.spyOn(window, "fetch").mockImplementation(() => new Promise(() => undefined));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AuthProvider>
            <RequireAuth>
              <div>protected</div>
            </RequireAuth>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const loadingEl = screen.getByText("Verifying session…");
    expect(loadingEl).toHaveClass("bg-canvas", "text-ink-muted");
    expect(container.innerHTML).not.toContain("bg-slate-");
  });
});
