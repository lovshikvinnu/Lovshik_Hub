# Lovshik Hub — Frontend UX/UI Redesign: Audit & Implementation Plan

> **Status:** Proposal — **Awaiting Owner Review & Approval** (Planning-Only; zero code, CSS, dependency, or backend changes made)
> **Design Direction:** *Minimal Premium — Quiet Engineering*
> **Repository Baseline:** `main` @ `dba87838dcfdb922c1cdf62d81253ba2ebb2fc80b0e71e6f3ff0363f5985ede2` (tag `v1.1.0`)
> **Branch:** `docs/frontend-redesign-audit-and-plan`
> **Risk Tier (IES):** Moderate (frontend design system, IA, and component refactor); **Elevated** solely for Decision Gate **D1** (theme persistence vs. existing CSP & zero-web-storage test invariants)

---

## Executive Context & Baseline Note

The redesign brief references Lovshik Hub `v1.0.0`. At the time of this audit, `main` has already advanced to **`v1.1.0` (`dba8783`)**, which shipped a dark-only graphite/zinc/blue (`#3b82f6`) refinement (`M8`). This audit evaluates the **actual code on `main` (`v1.1.0`)** against the new, stricter design specification:

1. **Accent direction changed:** Current `v1.1.0` still uses a generic blue accent (`#3b82f6`). The new brief explicitly rejects blue/purple SaaS aesthetics in favor of an understated **mineral green / muted olive** accent.
2. **Dual-theme requirement:** Current `v1.1.0` is **dark-only** (`color-scheme: dark`, hardcoded dark `index.html`, dark-only RGBA overlays and button foregrounds). The new brief mandates **first-class Dark and Light themes** with system preference detection, manual switching, persistence, and zero incorrect-theme flash (FOUC).
3. **Architecture & maintainability gaps remain:** Even after `M8`, the frontend carries **13 duplicated formatting helpers**, a **1,767-line `BackupsPage.tsx` monolith**, **66 hardcoded color/hex/rgba occurrences**, **real WCAG 2.1 AA contrast failures**, **1 leftover `bg-slate-950` screen (`RequireAuth.tsx`)**, and a **9-tab flat app-detail bar** with no dedicated cross-system Overview landing page.

No application files were modified. Implementation must not start until the owner explicitly approves this plan and resolves **Decision Gates D1–D4** at the end of this document.

---

## Non-Negotiable Engineering Constraints & IES Governance

Every phase of implementation must preserve:

- **Backend API contracts:** Zero breaking changes to any route under `/api/v1/*` (`apps`, `audit`, `auth`, `backups`, `deployments`, `health`, `observability`, `overrides`, `ports`, `routes`, `secrets`). Zero new database migrations (remain on Alembic `0004_m5_backups_and_restore`).
- **Authentication & CSRF:** Server-side SQLite sessions via `HttpOnly` + `SameSite=Lax` cookie (`hub_session`), `Secure=true` in production, and strictly **in-memory** `X-CSRF-Token` stored in a React ref (`AuthContext.tsx`). Zero silent replay on `403 CSRF_VALIDATION_FAILED`.
- **Write-only secrets:** `SecretsTab` never displays, caches, logs, hashes, or previews secret values; password inputs use `autoComplete="new-password"` and clear on submit and unmount.
- **Strict Content Security Policy (CSP):** Both `hub/app.py` (`_UI_SECURITY_HEADERS`) and `config/caddy/Caddyfile.prod` enforce:
  ```text
  default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'
  ```
  (`Caddyfile.prod` additionally sets `frame-ancestors 'none'; base-uri 'self'`.) Therefore: **no external CDN fonts/scripts/styles**, **no inline `<script>` tags**, and **no `dangerouslySetInnerHTML`**.
- **Auditability & destructive guards:** All confirmation flows (`Purge`, `Unregister`, `Stop`, `Rollback`, `Live Restore`, `Prune`, `Reset Overrides`, `Hook Approve/Revoke`, `Secret Delete`) retain exact typed confirmations, checkboxes, and required reason fields.
- **IES Risk Classification & Review:**
  - *P1 (Tokens, Theme Infrastructure, Utilities, Primitives):* **Moderate** (Elevated if D1 alters test storage rules or backend `index.html` serving). Requires independent review + full Vitest + contrast & FOUC verification.
  - *P2–P4 (Shell, Global Pages, App Detail Workspace):* **Moderate**. Requires independent review + Vitest + manual dual-theme & responsive verification.
  - *P5 (QA, Visual/A11y Audit, Docs):* **Low**. Requires build/test/CSP gate sign-off.
  - *Zero `docker`, zero runtime npm dependencies added* (existing stack: React `18.3.1`, React Router `6.28.0`, TanStack Query `5.62.0`, Tailwind CSS `3.4.15`, Lucide `0.460.0`, Vite `5.4.11`, TypeScript `5.6.3`, Vitest `2.1.6`).

---

## A. Current-State UX & Technical Audit

### A.1 Stack & Codebase Footprint (`frontend/`)

Total inspected frontend source (excluding tests/config): **9,539 lines** across 32 files.

| Layer | Files | Notable Size / Observation |
| :--- | :--- | :--- |
| Config & Entry | `index.html` (13), `tailwind.config.js` (44), `src/index.css` (146), `src/main.tsx` (10), `src/App.tsx` (61) | Dark-only `color-scheme: dark` hardcoded in both `index.html` and `index.css`. |
| Auth & API | `src/auth/AuthContext.tsx` (113), `src/auth/RequireAuth.tsx` (22), `src/api/client.ts` (150), `src/api/endpoints.ts` (422), `src/api/types.ts` (774) | Clean separation; strong RFC 9457 `HubProblemError` envelope parsing; typed endpoints match backend routers 1:1. |
| Shared Components | `AppShell` (188), `HostTelemetryBar` (141), `StateBadge` (109), `Modal` (64), `ProblemAlert` (56), `CursorLoadMore` (31), `EmptyState` (22), `PageHeader` (21), `BrandMark` (15) | No shared `Banner`, `DataTable`, `KeyValueList`, `ConfirmModal`, `MetricBar`, or `ThemeToggle`. |
| Global Pages | `BackupsPage` (**1,767**), `SystemStatusPage` (428), `AppDetailShellPage` (305), `AppsOverviewPage` (255), `AuditLogsPage` (218), `RoutesPage` (157), `RegisterAppDrawer` (128), `LoginPage` (96) | `BackupsPage.tsx` accounts for **18.5%** of the entire frontend codebase. |
| App Detail Tabs | `BackupsTab` (636), `LogsTab` (617), `OverridesTab` (590), `OverviewLifecycleTab` (460), `SecretsTab` (431), `RuntimeTab` (358), `DeploymentsTab` (350), `PortsTab` (280), `RoutesTab` (189) | 9 flat tabs rendered horizontally; several large tabs duplicate layout boilerplate. |
| Tests | `app.test.tsx` (7), `appDetail.test.tsx` (7), `backups.test.tsx` (6), `observability.test.tsx` (5) | **25 Vitest tests**; jsdom environment; zero visual regression, contrast, or light-theme tests. |

### A.2 Existing Route Structure

All authenticated routes render inside `<RequireAuth><AppShell /></RequireAuth>`:

- `/login` — `LoginPage`
- `/` — redirects (`Navigate`) to `/apps` (no cross-system Overview screen)
- `/apps` — `AppsOverviewPage` (with `RegisterAppDrawer`)
- `/apps/:appId` — `AppDetailShellPage` (`?tab=overview|deployments|runtime|routes|ports|overrides|secrets|logs|backups`)
- `/routes` — `RoutesPage`
- `/backups` — `BackupsPage`
- `/system` — `SystemStatusPage`
- `/audit-logs` — `AuditLogsPage`
- `*` — redirects to `/apps`

### A.3 Verified Defects, Inconsistencies & Usability Issues

| Category | Evidence in Current Codebase (`v1.1.0`) | Impact |
| :--- | :--- | :--- |
| **Theme lock (dark-only)** | `index.html:2,6,9` hardcodes `bg-[#0c0d0f]`, `text-[#eceef1]`, `meta name="color-scheme" content="dark"`. `index.css` defines only `:root` dark tokens. Zero `prefers-color-scheme` or toggle logic. | Fails mandatory dual-theme requirement. |
| **Rejected accent palette** | `--accent: #3b82f6`, `--accent-hover: #2563eb`, `--status-info: #60a5fa`, `--status-info-text: #9cc3f8` read as generic developer-SaaS blue. | Conflicts with *Quiet Engineering* mineral-green/olive brief. |
| **WCAG 2.1 AA contrast failures** | Measured mathematically: `text-muted` `#6b7280` scores **4.02:1** on canvas (`#0c0d0f`), **3.85:1** on surface (`#111316`), **3.64:1** on subtle (`#17191d`) — **fails AA (4.5:1) everywhere**. White `#ffffff` on `--accent` `#3b82f6` scores **3.68:1** (fail). White on `--status-critical` `#ef4444` scores **3.76:1** (fail). | Sub-accessible metadata labels, table headers, and primary/destructive buttons. |
| **Leftover legacy styling** | `frontend/src/auth/RequireAuth.tsx:11` still uses `bg-slate-950 text-slate-400`. `StateBadge.tsx:64` hardcodes `text-[#b6d3fb]`. `OverviewLifecycleTab.tsx:328` hardcodes `hover:bg-[#ca8a04]`. | Visible color seams during session verification and badge/button states. |
| **Hardcoded colors & button sprawl** | **66** occurrences of raw hex / `rgba()` / Tailwind palette classes across non-test source files; **13** inline copies of `bg-[var(--status-critical)] ... hover:bg-[#dc2626]` buttons instead of a single `.ui-btn-danger-solid` class. | Makes theming fragile and error-prone. |
| **Test-coupled visual class** | `RuntimeTab.tsx:204–207` uses raw `bg-rose-500` / `bg-amber-500` / `bg-emerald-500` purely because `observability.test.tsx` asserts the class string `bg-rose-500`. | Couples visual tokens to unit test implementation details. |
| **Helper duplication** | **13 duplicated formatting functions**: `formatTs` (6 copies), `formatBytes` (3 copies), `formatGiB` (2 copies), `formatUptime` (2 copies), plus inconsistent timestamp formats (`toLocaleString()` vs `toLocaleDateString()` vs `slice(11, 23)`). | Subtle formatting drift across pages and tabs. |
| **Banner & table duplication** | **35** hand-coded `border-l-2` banner/callout blocks and **18** `<table>` implementations with slight padding/header inconsistencies (`ui-th` vs raw `px-4 py-2`). | Visual drift and redundant JSX. |
| **Monolithic `BackupsPage.tsx`** | 1,767 lines combining repo health, S3 offsite replication, 3 tables, 5 filters, and 6 modals in one component. | Hard to review, test, or maintain safely. |
| **No system-level Overview page** | `/` immediately redirects to `/apps`. Operators checking overall hub health must bounce between `/apps`, `/system`, `/backups`, and `/audit-logs`. | Slower operational triage on first visit. |
| **Flat 9-tab App Detail bar** | `Overview`, `Deployments`, `Runtime`, `Routes`, `Ports`, `Overrides`, `Secrets`, `Logs`, `Backups` sit in one horizontal scrolling row — mixing high-level views with related config pairs (`Overrides`/`Secrets`, `Routes`/`Ports`). | Horizontal overflow on laptops/tablets; harder mental grouping. |
| **Forms, loading & empty states** | Several pages use bare `<div className="py-12 text-center">Loading…</div>` instead of restrained skeletons or consistent loading indicators; `EmptyState` is absent on several tables (inline `<tr>` text instead); inline form validation relies largely on native HTML5 `required` bubbles + server `422` `ProblemAlert`. | Uneven polish and abrupt layout shifts on data load. |
| **Filtering limitations (backend-bound)** | `AppsOverviewPage` filters client-side *only over loaded cursor pages* (warns when `hasNextPage`); `RoutesPage` has no search/filter controls; `AuditLogsPage` is exact-match only. | Must communicate loaded-page scope honestly without fabricating server-side search endpoints. |
| **Accessibility gaps** | `Modal.tsx` lacks initial focus placement, focus trapping, and focus restoration on close (unlike `AppShell`'s mobile drawer). `AppDetailShellPage` tabs lack `aria-controls` / `tabpanel` `id` wiring. `HostTelemetryBar` hides completely (`return null`) while loading, causing vertical layout shift when data arrives. Tables lack explicit `scope="col"` on `<th>` / `scope="row"` on key-value rows. | Keyboard and screen-reader ergonomics below engineering standard; avoidable CLS. |
| **Responsive polish** | On `< lg`, `AppShell` stacks a `40px` mobile header *above* a wrapping `HostTelemetryBar`, consuming ~80–110px before content. Wide tables (`BackupsPage` 10 cols, `DeploymentsTab` 7 cols) rely solely on horizontal scroll without column priority hiding. | Tight vertical space on phones/tablets. |

---

## B. Proposed Design System — *Minimal Premium: Quiet Engineering*

### B.1 Visual Character & Colour Philosophy

Think precision hardware instrumentation and quiet technical publications: neutral graphite/charcoal in dark mode, clean architectural off-white/paper in light mode, disciplined hairlines, generous breathing room, and a single understated **mineral green (sage/spruce)** accent used sparingly for active indicators, focus rings, and primary actions.

**Explicitly excluded:** electric/SaaS blue, purple, indigo, gradients, decorative blobs/orbs, glassmorphism (`backdrop-blur`), beige/rust clichés, `rounded-xl`/`2xl` cards, heavy drop shadows, bento grids, and gratuitous animations.

### B.2 Complete Design Tokens (WCAG 2.1 AA Verified)

All foreground text tokens below were mathematically verified via WCAG 2.1 relative luminance formula to pass **≥ 4.5:1** across **every** surface (`canvas`, `surface`, `subtle`, `elevated`).

#### Dark Theme (`[data-theme="dark"]`)

| Token | Hex / Value | Role | Contrast (canvas / surface / subtle / elevated) |
| :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#111211` | App viewport background | — |
| `--bg-surface` | `#171918` | Primary panels, sidebar, top bar, table header | — |
| `--bg-subtle` | `#1e211f` | Hover rows, section bars, inset wells | — |
| `--bg-elevated` | `#232725` | Modals, drawers, popovers | — |
| `--border-hairline` | `#2a2f2c` | Primary 1px structural dividers | Decorative structural |
| `--border-strong` | `#3c433f` | Inputs, buttons, modal frames | `1.74:1` (paired with fill delta) |
| `--text-primary` | `#e8eae8` | Titles, primary values, active nav | **15.53 / 14.61 / 13.44 / 12.51** |
| `--text-secondary` | `#a5ada7` | Body copy, inactive nav, table cells | **8.17 / 7.69 / 7.07 / 6.58** |
| `--text-muted` | `#8b938d` | Metadata, table headers, timestamps | **5.95 / 5.60 / 5.15 / 4.79** *(fixes `v1.1.0` AA fail)* |
| `--accent` | `#7e9b85` | Mineral green primary fill, active bar, focus ring | `5.82:1` non-text on surface |
| `--accent-hover` | `#93ae99` | Primary button hover | — |
| `--accent-text` | `#96b39d` | Links, active subtle labels | **8.25 / 7.77 / 7.14 / 6.65** |
| `--accent-ink` | `#101411` | Text on `--accent` primary button | **6.12:1** (`7.75:1` on hover) |
| `--accent-subtle` | `rgba(126, 155, 133, 0.12)` | Subtle active tint | — |
| `--status-healthy` | `#6ea87d` | Dots, bars, left-accent border | `6.36:1` non-text on surface |
| `--status-healthy-text` | `#92c49f` | Healthy text/badges | **9.49 / 8.93 / 8.22 / 7.65** |
| `--status-warning` | `#c49d4f` | Dots, bars, left-accent border | `6.97:1` non-text on surface |
| `--status-warning-text` | `#d9bb7c` | Warning text/badges | **10.15 / 9.55 / 8.78 / 8.17** |
| `--status-critical` | `#cf6666` | Dots, bars, left-accent border | `4.83:1` non-text on surface |
| `--status-critical-text` | `#e89696` | Error text/badges | **8.26 / 7.77 / 7.14 / 6.65** |
| `--status-critical-fill` | `#b84747` | Solid destructive confirm button | `#fff` text: **5.21:1** *(fixes `v1.1.0` fail)* |
| `--status-critical-fill-hover` | `#a33b3b` | Solid destructive hover | — |
| `--status-info` | `#7b999c` | Muted mineral slate-teal dot/border (non-blue) | `5.79:1` non-text on surface |
| `--status-info-text` | `#9eb9bc` | Info / queued / transitional text | **9.05 / 8.51 / 7.83 / 7.29** |
| `--status-neutral` | `#8b938d` | Stopped, disabled, pruned dots | — |
| `--shadow-elevated` | `0 8px 24px rgba(0, 0, 0, 0.40)` | Modals/drawers only | — |
| `--scrim` | `rgba(0, 0, 0, 0.62)` | Modal/drawer backdrop | — |

#### Light Theme (`[data-theme="light"]`)

| Token | Hex / Value | Role | Contrast (canvas / surface / subtle / elevated) |
| :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#f6f7f6` | App viewport background (cool mineral paper) | — |
| `--bg-surface` | `#ffffff` | Primary panels, sidebar, top bar | — |
| `--bg-subtle` | `#eef0ee` | Hover rows, section bars, inset wells | — |
| `--bg-elevated` | `#ffffff` | Modals, drawers, popovers | — |
| `--border-hairline` | `#dfe3df` | Primary 1px structural dividers | Decorative structural |
| `--border-strong` | `#c4cbc5` | Inputs, buttons, modal frames | `1.65:1` (paired with fill delta) |
| `--text-primary` | `#171a18` | Titles, primary values, active nav | **16.33 / 17.54 / 15.31 / 17.54** |
| `--text-secondary` | `#4b534e` | Body copy, inactive nav, table cells | **7.39 / 7.94 / 6.93 / 7.94** |
| `--text-muted` | `#606862` | Metadata, table headers, timestamps | **5.35 / 5.75 / 5.02 / 5.75** |
| `--accent` | `#3d5e48` | Deep spruce/mineral green primary fill | `7.26:1` non-text on surface |
| `--accent-hover` | `#314c3a` | Primary button hover | — |
| `--accent-text` | `#34513e` | Links, active subtle labels | **8.17 / 8.78 / 7.66 / 8.78** |
| `--accent-ink` | `#ffffff` | Text on `--accent` primary button | **7.26:1** (`9.44:1` on hover) |
| `--accent-subtle` | `rgba(61, 94, 72, 0.08)` | Subtle active tint | — |
| `--status-healthy` | `#2c6b42` | Dots, bars, left-accent border | `6.39:1` non-text on surface |
| `--status-healthy-text` | `#255c38` | Healthy text/badges | **7.33 / 7.88 / 6.88 / 7.88** |
| `--status-warning` | `#8c6216` | Dots, bars, left-accent border | `5.42:1` non-text on surface |
| `--status-warning-text` | `#74500f` | Warning text/badges | **6.75 / 7.25 / 6.33 / 7.25** |
| `--status-critical` | `#a63636` | Dots, bars, left-accent border | `6.56:1` non-text on surface |
| `--status-critical-text` | `#8f2c2c` | Error text/badges | **7.62 / 8.19 / 7.15 / 8.19** |
| `--status-critical-fill` | `#a63636` | Solid destructive confirm button | `#fff` text: **6.56:1** |
| `--status-critical-fill-hover` | `#8f2c2c` | Solid destructive hover | — |
| `--status-info` | `#3a5d61` | Mineral slate-teal dot/border | `7.20:1` non-text on surface |
| `--status-info-text` | `#2f4e52` | Info / queued / transitional text | **8.38 / 9.00 / 7.86 / 9.00** |
| `--status-neutral` | `#606862` | Stopped, disabled, pruned dots | — |
| `--shadow-elevated` | `0 8px 24px rgba(23, 26, 24, 0.12)` | Modals/drawers only | — |
| `--scrim` | `rgba(23, 26, 24, 0.42)` | Modal/drawer backdrop | — |

### B.3 Semantic Tint Surface Tokens (Replaces Hardcoded `rgba(...)`)

Define paired `--status-*-bg` and `--status-*-border` variables per theme so badges, `ui-btn-danger`, and micro-tags adapt cleanly in **both** Dark and Light themes without a single hardcoded `rgba(...)` inside JSX.

- Example: Dark `--status-healthy-bg: rgba(110, 168, 125, 0.10)`, Light `--status-healthy-bg: rgba(44, 107, 66, 0.08)` (repeat for `warning`, `critical`, `info`, `accent`).
- Terminal log surface (`LogsTab`): intentionally uses a dedicated `--bg-terminal` token (dark `#111211` in dark mode; crisp neutral `#f2f4f2` with `--text-primary` in light mode — never jarring pitch-black box slapped onto a bright white page).

### B.4 Typography Scale

Strictly **offline native system stacks** (zero `@fontsource`, zero CDN fetches, compliant with `default-src 'self'` CSP):

- **Sans (`--font-sans`):** `ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`
- **Mono (`--font-mono`):** `ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace` — reserved strictly for IDs, SHAs, paths, hostnames, ports, commands, env/secret keys, JSON snapshots, log lines, and numeric telemetry values.

| Role | Size / Line-Height | Weight | Tracking | Font |
| :--- | :--- | :--- | :--- | :--- |
| Page Title (`h1`) | `18px / 24px` (`1.125rem`) | `600` | `-0.015em` | Sans |
| Section Heading (`h2`) | `13px / 18px` (`0.8125rem`) | `600` | `-0.005em` | Sans |
| Card / KPI Metric | `20px / 26px` (`1.25rem`) | `600` | `-0.02em` | Mono + `tabular-nums` |
| Body / Nav / Primary Controls | `13px / 20px` | `400` / `500` | normal | Sans |
| Table Cell / Form / Button | `12px / 18px` | `400` / `500` | normal | Sans (Mono for IDs/nums) |
| Table Column Header / Eyebrow | `11px / 16px` | `500` | `+0.06em` uppercase | Sans |
| Log Line / Code Pre | `12px / 20px` | `400` | normal | Mono + `tabular-nums` |

### B.5 Spacing, Layout, Borders, Radii & Elevation

- **Spacing grid:** Strict `4px` base (`4, 8, 12, 16, 20, 24, 32`). Standard section vertical gap: `20px` (`space-y-5`); panel internal padding: `16px` (`p-4`); dense table cell padding: `10px 16px` (`py-2.5 px-4`).
- **Shell dimensions:**
  - Sidebar: fixed `224px` (`lg:w-56`), collapses to slide-over drawer `< lg`.
  - Top bar (`HostTelemetryBar`): fixed **`40px` (`min-h-10`)** slot reserved during loading (skeleton placeholders eliminate CLS!).
  - Main canvas: centered max width `1200px` (`max-w-[1200px]`), horizontal padding `20px` (`px-5`) / `28px` (`lg:px-7`).
- **Radii:** `4px` (`rounded`) micro-tags & kbd chips; `6px` (`rounded-md`) inputs, buttons, banners, status badges; `8px` (`rounded-lg`) panels, modals, drawers. Never `rounded-xl`, `rounded-2xl`, or `rounded-full` (except `6px` status dots and `h-1` progress tracks).
- **Elevation:**
  - Dark mode: **flat surface stepping** (`canvas` → `surface` → `subtle` → `elevated`) + `1px` hairlines; shadow only on modals/drawers.
  - Light mode: `1px` hairlines + ultra-subtle `0 1px 2px rgba(23, 26, 24, 0.04)` on `.ui-panel` only (keeps white panels distinct from `#f6f7f6` canvas without looking card-heavy).
- **Motion:** Functional only (`120ms–160ms ease-out` color/border/opacity transitions; drawer slide `180ms`; spinner strictly on active async operations). Honor `@media (prefers-reduced-motion: reduce)`.
- **Iconography:** `lucide-react`, `strokeWidth={1.5}` for empty states/headers, `1.75` for inline controls; sizes `14px` (`h-3.5 w-3.5`) or `16px` (`h-4 w-4`). Never decorative colored icon tiles.

### B.6 Theme Architecture, Persistence & Zero-FOUC Strategy *(Decision Gate D1)*

Because `hub/app.py` and `Caddyfile.prod` enforce `script-src 'self'` (blocking inline `<script>`) **and** `app.test.tsx` / `appDetail.test.tsx` spy on `Storage.prototype.setItem` / `sessionStorage.setItem` to prove **zero auth/secret persistence**, theme persistence must be explicitly decided by the owner before implementation:

| Option | Mechanism | Zero-FOUC? | Persists? | CSP Impact | Test / Backend Impact |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Option A *(Recommended)*** | External tiny `/theme-init.js` loaded in `<head>` (sync, ~250 B, in `frontend/public/`) reading `localStorage.getItem("hub_theme")` (`"light" \| "dark" \| "system"`, default `"system"`) + `prefers-color-scheme` and setting `document.documentElement.dataset.theme` **before first paint**. | **Yes** (same-origin blocking script before CSS paints) | **Yes** (per browser) | **Zero CSP change** (`script-src 'self'` permits same-origin `.js`!) | Narrow `app.test.tsx` / `appDetail.test.tsx` spies to verify `setItem` is **never called with any key other than `"hub_theme"`** (zero backend edits). |
| **Option B** | Non-auth cookie `hub_theme` (`SameSite=Lax`, not `HttpOnly`) + backend `serve_spa_or_asset` / Caddy rewriting `<html data-theme="...">`. | Yes | Yes | Zero CSP change | **Requires backend (`hub/app.py`) + Caddy template changes**; contradicts frontend-only scope. |
| **Option C** | Pure `prefers-color-scheme` + React in-memory toggle only. | Partial (first load matches OS) | **No** (resets on reload) | Zero change | Zero change — **fails brief requirement #5 ("Persistence of user preference")**. |

**Recommended choice for D1:** **Option A**, strictly allowlisting the single non-sensitive preference key `hub_theme` (`"system" | "light" | "dark"`), with zero auth/session/CSRF/secret data ever touching web storage, and updating Vitest spies to assert `every call to setItem uses key === "hub_theme"` (plus zero `sessionStorage` calls).

**Fallback without FOUC if JS fails:** `index.html` drops hardcoded `bg-[#0c0d0f]` and pairs `<meta name="color-scheme" content="light dark" />` with `@media (prefers-color-scheme: light)` / `@media (prefers-color-scheme: dark)` CSS defaults on `:root:not([data-theme])`, so even before or without JS, `html`/`body` immediately paints the OS theme.

**Manual Theme Control:** Clean 3-state segmented toggle (`System` / `Light` / `Dark`) in the `AppShell` sidebar footer (and unobtrusive compact icon toggle on `LoginPage` corner), keeping `document.documentElement.dataset.theme` and `<meta name="color-scheme">` in sync, and listening to `matchMedia("(prefers-color-scheme: dark)")` `"change"` events when mode is `"system"`.

---

## C. Information Architecture

### C.1 Primary Navigation Evaluation (Grounded in Real Backend Capabilities)

| Proposed Area | Maps to Existing Route & APIs | Recommendation |
| :--- | :--- | :--- |
| **Overview** | New `/overview` (or `/` instead of redirect) synthesizing `appsApi.list` + `observabilityApi.getSystemStatus` + `backupsApi.getStatus` + `auditApi.list({ limit: 8 })`. **Zero new backend APIs needed.** | **Propose as optional Decision Gate D2:** A calm, single-glance operational overview (host posture, app health summary, recent backup freshness, active warnings, latest 8 audit events) instead of jumping straight into `/apps`. |
| **Applications** | `/apps` (`AppsOverviewPage`) | Retain & refine as primary inventory table + registration drawer. |
| **Networking** | `/routes` (`RoutesPage`) | **Rename nav label** `Routes` → `Networking`? Keep route URL `/routes` (backward-compatible) with subtitle clarifying Caddy ingress routes (note: cross-app host ports API does not exist globally — only per-app `/api/v1/apps/{app_id}/ports`, so do NOT invent a fake global ports page). |
| **Backups** | `/backups` (`BackupsPage`) | Retain; split monolith into modular sub-components. |
| **System** | `/system` (`SystemStatusPage`) | Retain (label `System` or `Infrastructure` — concise `System` keeps sidebar clean). |
| **Audit Trail** | `/audit-logs` (`AuditLogsPage`) | Refine label `Audit Logs` → `Audit Trail` (keep URL `/audit-logs`). |

### C.2 Application Detail Workspace Evaluation *(Decision Gate D3)*

Current `v1.1.0` shows **9 flat horizontal tabs**: `Overview`, `Deployments`, `Runtime`, `Routes`, `Ports`, `Overrides`, `Secrets`, `Logs`, `Backups`.

Proposed **6-section grouped workspace** (progressive disclosure with zero lost functionality and **full backward compatibility** for every existing `?tab=<id>` link):

1. **Overview** *(default)* — App provenance metadata, Lifecycle Controls (`Deploy`, `Start`, `Stop`, `Restart`), compact **live Runtime summary** (containers, health, memory bar, networks — expandable/inline with full Runtime view), and calm collapsed Danger Zone (`Unregister` / `Purge`).
2. **Deployments** — History table, provenance drawer (`effective_config`, SHA-256s, `image_tags`, `log_tail`), explicit `Rollback`.
3. **Configuration** — Sub-navigation toggle (segmented hairline control): **`Overrides`** (3-tier diff, sparse editor, history, reset) | **`Secrets`** (write-only SOPS + `age` status, upsert, delete).
4. **Networking** — Sub-navigation toggle: **`Routes`** (Caddy ingress editor, sync status) | **`Ports`** (Tier-2 declared host port approvals/revocations).
5. **Logs** — Sharp terminal frame with Historical & Live SSE modes.
6. **Backups** — Declared backup volumes, `pre_backup_hook` SHA-256 approval & drift detection, app-scoped backup/restore history & modals.

*Legacy query-param compatibility:* `?tab=runtime` opens **Overview** scrolled/focused to Runtime (or retains a dedicated sub-view); `?tab=overrides` / `?tab=secrets` open **Configuration** on the matching sub-tab; `?tab=routes` / `?tab=ports` open **Networking** on the matching sub-tab. Zero broken bookmarks or docs links.

### C.3 Core Operator User Journeys

1. **First-visit triage:** Login → Overview (if D2 approved) or Applications → spot degraded app / stale backup / active warning → one click directly to the offending app/section.
2. **Register & launch a new app:** Applications → `Register App` drawer (`hub-app.yaml` + `compose.yaml`) → inline `422` field error inspection if rejected → App Detail → `Configuration / Secrets` (seed required keys) → `Overview` (`Deploy`, live `202` polling) → `Networking / Routes` (enable once `running_healthy`).
3. **Incident investigation:** Host telemetry bar warning link → `System` (or App Detail → `Overview` runtime metrics) → `Logs` (Live SSE with service/stream/text filters, pause/resume/download) → `Deployments` (inspect last diff or trigger explicit `Rollback`).
4. **Backup & DR drill:** `Backups` → inspect Local Primary & Offsite S3 band → trigger Layer 1 / Full / Sync Now → run `Drill` (or `Stage` + copy offline CLI command) → verify checksums/integrity tags.

---

## D. Page-by-Page Redesign Specification

Every page shares: `PageHeader` (concise `h1`, one-line descriptor, right-aligned actions, bottom hairline), `Banner` for status/degraded/warning notices, `DataTable` styling (`bg-subtle` header OR title bar, never doubled), `tabular-nums`, monospace IDs, and skeleton loading states matching final geometry to avoid CLS.

### D.1 `LoginPage` (`/login`)
- **Purpose:** Single-admin authentication entry.
- **Hierarchy:** BrandMark + wordmark → `"Administrator sign-in"` → `ProblemAlert` (when error) → Username / Password → Sign in → subtle session note.
- **Layout:** Centered `360px` panel on `bg-canvas`; compact theme switcher pinned unobtrusively at top-right viewport corner (`16px` inset).
- **States:** Submitting disables button (`Signing in…`); `401` / rate-limit shows clean `ProblemAlert` without shifting layout wildly. Also fix `RequireAuth.tsx` loading screen to use semantic tokens (`bg-canvas text-ink-muted`) instead of `bg-slate-950`.
- **Responsive:** Full-width with `16px` horizontal padding below `400px`.

### D.2 `OverviewPage` (`/`, optional — *Decision Gate D2*)
- **Purpose:** Calm 5-second operational posture snapshot across existing endpoints.
- **Hierarchy:**
  1. Active critical/warning strip (only shown when warnings > 0 or agent offline).
  2. Host & Control-Plane 4-cell hairline strip (CPU, RAM available/total, Containers running/total, Backups freshness) — direct links to `/system` and `/backups`.
  3. 2-column split (`lg:grid-cols-[1.4fr_1fr]`): **Applications attention list** (degraded/failed/deploying first, otherwise healthy count + quick link to `/apps`) | **Recent Audit Events** (latest 8 sanitized rows + link to `/audit-logs`).
- **Components:** `PageHeader`, `Banner`, `MetricStrip`, `DataTable` (compact), `StateBadge`.
- **Degraded/Empty:** If agent offline, host metrics show `—` with calm warning banner while SQLite app counts and audit rows remain visible.
- **Responsive:** Single column below `lg`.

### D.3 `AppsOverviewPage` (`/apps`) & `RegisterAppDrawer`
- **Purpose:** Authoritative inventory of registered apps and static registration workflow.
- **Hierarchy:** `PageHeader` (`Register App` primary CTA) → compact inline summary rail (dot + label + count, `gap-x-5 gap-y-2`, no broken dividers on wrap) → search & state filter toolbar (with honest `"loaded pages"` hint when `hasNextPage`) → flat table (`Application`, `Source`, `Desired`, `Actual`, `Ingress`, `Updated`, `Open →`).
- **Empty/Loading/Error:** Skeleton rows (4 rows) while loading; `EmptyState` with primary `Register App` CTA when zero apps; `ProblemAlert` on fetch failure.
- **`RegisterAppDrawer`:** Right-side `Modal` (`drawer`), quiet info `Banner` noting static validation never auto-deploys, monospace `hub-app.yaml` / `compose.yaml` textareas with clear labels and inline `ProblemAlert` field list.
- **Responsive:** Hide `Source` and `Updated` columns below `md` (accessible on App Detail).

### D.4 `RoutesPage` (`/routes` — Nav: `Networking`)
- **Purpose:** Cross-app Caddy ingress inventory and manual reconciliation.
- **Hierarchy:** `PageHeader` (`Reconcile Routes` secondary button) → sync result / error `Banner` → client-side filter bar over loaded pages (search hostname/app_id + enabled toggle filter) → flat table (`Hostname`, `App`, `Upstream`, `TLS`, `Enabled`, `Sync Status`, `Last Synced`, `Last Error`).
- **States:** Empty state explains routes are created lazily when ingress is enabled; inline error tooltip/truncation with full message in expandable or detail view.
- **Responsive:** Hide `TLS` and `Last Synced` below `md`.

### D.5 `BackupsPage` (`/backups`) — *Decompose Monolith*
- **Purpose:** Dual-target Restic backup health (local + S3 offsite), snapshots, restores, and UTC schedules.
- **Decomposition:** Break 1,767 lines into `frontend/src/pages/backups/`:
  - `BackupsPage.tsx` (query orchestration & layout shell)
  - `RepoHealthBand.tsx` (unified 2-column hairline panel: Local Primary | Offsite S3 `data-testid="offsite-s3-card"`)
  - `BackupHistorySection.tsx` (5-filter bar + flat table + cursor pagination)
  - `RestoreJobsSection.tsx` (verification badges + offline CLI snippet copy button!)
  - `SchedulesSection.tsx` (UTC cadence table + enable/pause toggle)
  - `BackupModals.tsx` (Init Local, Init S3, Check, Prune, Restore, Schedule Create/Edit, Delete Schedule — all preserving exact typed confirmations and `dry_run: true` default).
- **States:** Agent-offline warning banner preserves full cached SQLite history; low-disk warning tint; disabled buttons with clear inline reason tooltips.
- **Responsive:** Unified 2-col repo band stacks vertically `< lg`; horizontal scroll with pinned `Actions` on narrow tables.

### D.6 `SystemStatusPage` (`/system`)
- **Purpose:** Host telemetry, Docker cgroup v2 capability matrix, memory budget, disk mounts, backup summary, and active warnings.
- **Hierarchy:** `PageHeader` (overall `StateBadge`, timestamp, `Refresh`) → agent-offline / Docker-unreachable `Banner` → `gap-px bg-hairline` 4-cell metric grid (CPU, RAM, Containers, `hub-caddy`) → Memory Budget `h-1` bar → 2-column split (Docker & Cgroup Capabilities | Disk Mounts with `shared with /` chip) → Backups Summary → Active Warnings list.
- **Responsive:** 4 → 2 → 1 grid columns cleanly without orphan borders.

### D.7 `AuditLogsPage` (`/audit-logs` — Nav: `Audit Trail`)
- **Purpose:** Append-only, sanitized security and lifecycle audit log explorer.
- **Hierarchy:** `PageHeader` → single-row hairline exact-match filter bar (`action`, `target_type`, `target_id`, `outcome`, `Apply`, `Reset`) → flat expandable table with keyboard-accessible expand toggle button (`aria-expanded`), monospace JSON detail panel on `bg-canvas` showing Event ID, Request ID, Source IP, and pretty-printed `details`.
- **Responsive:** Hide `Target` and `Actor` below `md` (shown in expanded row details).

### D.8 `AppDetailShellPage` (`/apps/:appId`) & All 9 Sections
- **Shell Header:** Breadcrumb (`Apps / <app_id>`), `h1` name, subtle mono metadata (`GIT · manifest v1.0`), `desired` + `actual` `StateBadge`s, live `202` deployment polling / completion `Banner`, underline `role="tablist"` with full `ArrowLeft`/`ArrowRight`/`Home`/`End` + `aria-controls`/`tabpanel` wiring.
- **Per-Tab Redesign:**
  1. **`Overview` (`OverviewLifecycleTab` + inline/sub-view `RuntimeTab`):** 2-col top grid (`Application Metadata` key-value table | `Lifecycle Controls` with optional `source_ref` override + Deploy/Start/Stop/Restart) → **Live Runtime** section (`h-1` memory bars using semantic tokens once `observability.test.tsx` is updated cleanly in P4, OOM/Restart Loop tags, CPU/PIDs/Net I/O, networks, volumes, graceful `503` retry) → calm hairline **Danger Zone** (Unregister & Purge modals preserving all typed guards + `remove_secrets` default `false`).
  2. **`Deployments` (`DeploymentsTab`):** Flat table + slide-over detail drawer (provenance key-value table, `image_tags`, `effective_config`, `log_tail` on `--bg-terminal`) + explicit Rollback modal.
  3. **`Configuration → Overrides` (`OverridesTab`):** Calm `pending_redeploy` / `clamped_fields` `Banner`s, compact Tier-1 limits rail (`gap-px`), 3-tier diff table, clean sparse editor + dynamic env rows, `409` `Reload latest` recovery, Reset modal, collapsible cursor Version History.
  4. **`Configuration → Secrets` (`SecretsTab`):** Strictly write-only; quiet encryption note `Banner`, `missing_required` / `pending_redeploy` `Banner`s, SOPS/`age` readiness strip, key status table (zero value previews/dots/lengths), `type="password"` `autoComplete="new-password"` upsert form cleared on submit & unmount, Delete modal warning when removing required key.
  5. **`Networking → Routes` (`RoutesTab`):** `running_healthy` requirement `Banner`, current route key-value table, clean edit form (`enabled` checkbox + `subdomain` label).
  6. **`Networking → Ports` (`PortsTab`):** Tier-2 notice `Banner`, declared ports table, Approve/Edit & Revoke modals preserving `loopback`/`lan`/`vpn`/`all_interfaces` scope defaults and reserved-port hints.
  7. **`Logs` (`LogsTab`):** Single integrated terminal frame (`--bg-terminal` viewport + hairline toolbar + status footer), Historical/Live toggle, service/stream/tail/text filters, Pause/Resume/Auto-scroll/Clear/Download, crisp `Last heartbeat:` & `"Showing newest 5,000 lines"` footer items, `Jump to bottom` button.
  8. **`Backups` (`BackupsTab`):** Declared backup volumes table + `Backup App Now`, `Pre-Backup Hook Approval` section (read-only argv chips + SHA-256 + `Drift Detected` `Banner` + Approve/Revoke), app backups & restores tables with Drill / Live Restore modals.

---

## E. Component & Utility Inventory

| Status | Path | Action |
| :--- | :--- | :--- |
| **Retain (as-is)** | `src/api/client.ts`, `src/api/endpoints.ts`, `src/api/types.ts`, `src/auth/AuthContext.tsx`, `src/components/BrandMark.tsx` | No structural changes; preserve all contracts. |
| **Refactor (minor)** | `src/auth/RequireAuth.tsx` | Replace leftover `bg-slate-950 text-slate-400` with semantic tokens. |
| **Refactor (moderate)** | `src/index.css`, `tailwind.config.js`, `index.html` | Replace blue dark-only tokens with dual-theme mineral-green/graphite/paper tokens + `--status-*-bg/-border/-fill` + `--bg-terminal` + `.ui-btn-danger-solid` / `.ui-btn-warning-solid` + `prefers-reduced-motion`. |
| **Refactor (moderate)** | `AppShell.tsx`, `HostTelemetryBar.tsx`, `StateBadge.tsx`, `Modal.tsx`, `ProblemAlert.tsx`, `CursorLoadMore.tsx`, `EmptyState.tsx`, `PageHeader.tsx` | Add `ThemeToggle` in `AppShell`, loading skeleton slot in `HostTelemetryBar`, full focus trap + return in `Modal`, dual-theme token classes in `StateBadge`/`ProblemAlert`. |
| **Decompose** | `src/pages/BackupsPage.tsx` (1,767 LOC) | Split into 6 focused modules under `src/pages/backups/` (target < 350 LOC each). |
| **Extract (new utility)** | `src/lib/format.ts` | Single source of truth for `formatTimestamp`, `formatDate`, `formatTime`, `formatBytes`, `formatGiB`, `formatUptime` (eliminates 13 duplicated functions). |
| **New primitive** | `src/theme/ThemeContext.tsx` + `src/components/ThemeToggle.tsx` + `public/theme-init.js` | System detection, manual 3-state selector (`System`/`Light`/`Dark`), persistence per D1, zero FOUC. |
| **New primitive** | `src/components/Banner.tsx` | Replaces 35 hand-coded `border-l-2` status/warning/info callouts with uniform `tone="info\|healthy\|warning\|critical"` + icon + dismiss slot. |
| **New primitive** | `src/components/KeyValueTable.tsx` | Uniform `scope="row"` metadata tables across Overview, Deployment Drawer, Routes, System. |
| **New primitive** | `src/components/Skeleton.tsx` | Restrained flat pulse-free (or subtle opacity) loading rows/bars matching page geometry. |
| **New primitive** | `src/components/MetricBar.tsx` | Unified `h-1` track progress bar with semantic threshold tones (`85%` warn, `95%` critical) — replaces inline color strings. |
| **New primitive** | `src/components/CopyButton.tsx` | Small clipboard helper for offline CLI recovery command, SHA-256 hashes, and request IDs (handles clipboard errors gracefully). |
| **New page (if D2 approved)** | `src/pages/OverviewPage.tsx` | Calm synthesis landing page using existing read endpoints only. |

---

## F. Technical Implementation Strategy

1. **Zero new runtime dependencies:** Everything uses existing Tailwind v3, CSS custom properties, React Context, and `lucide-react`.
2. **Tailwind + CSS variable layering:** Keep semantic aliases solid in `tailwind.config.js` (`canvas`, `surface`, `subtle`, `elevated`, `hairline`, `strong`, `ink`, `ink-secondary`, `ink-muted`, `accent`, `accent-hover`, `terminal`) and avoid Tailwind v3 `/opacity` modifiers on raw hex `var(...)` tokens — use explicit `--status-*-bg` and `--status-*-border` variables instead.
3. **Dual-theme from day one of implementation:** Never build dark first and retrofit light later. Define both `[data-theme="dark"]` and `[data-theme="light"]` in Phase 1 and verify every subsequent component in both themes simultaneously.
4. **Incremental, atomic commits & rollback safety:**
   - Each phase lands as a standalone reviewable PR/commit on a dedicated branch off `main`.
   - Zero backend or DB changes means any UI regression rolls back cleanly with a single `git revert` and `npm run build`.
5. **Preserving `v1.1.0` test stability:** Refactor `RuntimeTab` test assertion (`bg-rose-500` → semantic `data-tone="critical"` or CSS var class) in the same atomic commit as `MetricBar.tsx`, and keep all user-facing strings tested by Vitest (`Administrator sign-in`, `Custody OK (0600)`, `Last heartbeat:`, `Showing newest 5,000 lines`, etc.) unless intentionally improved alongside matching test updates.

---

## G. Testing & Quality Gates

| Gate | Requirement |
| :--- | :--- |
| **Typecheck & Build** | `cd frontend && npm run build` (`tsc --noEmit && vite build`) passes with zero errors/warnings. |
| **Existing + New Vitest Suite** | All 25 existing tests pass **plus** new unit/integration tests for: (a) `ThemeProvider` (`system` / `light` / `dark`, OS `matchMedia` change listener, persistence per D1); (b) `Modal` focus trap + `Escape` + focus return; (c) `Banner` / `MetricBar` / `format.ts`; (d) grouped App Detail navigation + legacy `?tab=` compatibility; (e) `OverviewPage` (if D2 approved); (f) `CopyButton` fallback. |
| **Security & CSP Checks** | Grep confirms: `0` external CDN/font URLs in `frontend/index.html` and `frontend/src/`; `0` `dangerouslySetInnerHTML`; `0` `document.cookie`; `0` `sessionStorage`; `localStorage` restricted strictly to key `"hub_theme"` (if D1 Option A approved) — zero auth/CSRF/secret keys. |
| **Contrast Verification** | Automated Python luminance check re-run on final CSS variables ensuring `>= 4.5:1` for all text pairings and `>= 3.0:1` for non-text status indicators/focus rings in **both** Dark and Light themes. |
| **Responsive Viewport Matrix** | Manual visual inspection (both Dark and Light themes) at `390×844` (mobile), `768×1024` (tablet), `1280×720` (laptop), and `1440×900` (desktop): zero horizontal page overflow, clean mobile drawer, non-wrapping tab bar, clear `thead` hierarchy. |
| **FOUC Smoke Test** | Hard-reload in Light mode and Dark mode (throttled CPU/network in browser DevTools) confirming zero inverse-theme flash before first paint. |
| **Optional Visual Regression** | Capture real post-redesign screenshots (Dark + Light) directly into `docs/assets/` after owner sign-off (zero mockups committed prior). |

---

## H. Phased Implementation Roadmap

| Phase | Scope | Dependencies | Risks | Acceptance Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **P0 — Decisions** | Owner reviews plan & confirms **D1–D4** (below). | None | Misaligned theme/IA preference | Explicit written approval on D1–D4. |
| **P1 — Foundation & Primitives** | Dual-theme tokens (`index.css`, `tailwind.config.js`, `index.html`, `public/theme-init.js` per D1), `ThemeContext`, `ThemeToggle`, `src/lib/format.ts`, `RequireAuth.tsx` cleanup, `Banner`, `KeyValueTable`, `MetricBar`, `Skeleton`, `CopyButton`, refactored `StateBadge`/`Modal`/`ProblemAlert`/`CursorLoadMore`/`EmptyState`/`PageHeader`. | P0 | Contrast drift, FOUC, test-spy update for `hub_theme` | Both themes compile cleanly; WCAG contrast script passes; `Modal` traps & returns focus; unit tests for theme/format/primitives pass; zero auth keys in storage. |
| **P2 — Shell, Telemetry & Login** | `AppShell` (sidebar, mobile drawer + theme toggle footer), `HostTelemetryBar` (reserved `40px` slot, zero CLS, theme-aware dots/separators), `LoginPage` (compact theme switcher, refined proportions). | P1 | Header height bloat on mobile; `HostTelemetryBar` test regressions | Zero CLS on load; mobile drawer Escape + focus return pass; `app.test.tsx` & `observability.test.tsx` green; clean in Dark & Light. |
| **P3 — Global Pages & `BackupsPage` Split** | `OverviewPage` (if D2 approved), `AppsOverviewPage` + `RegisterAppDrawer`, `RoutesPage` (`Networking`), `SystemStatusPage`, `AuditLogsPage` (`Audit Trail`), and modular `src/pages/backups/` decomposition. | P2 | Accidental regression in `BackupsPage` 6 modals or `offsite-s3-card` | `BackupsPage` decomposed (< 350 LOC per file); all confirmation guards & `data-testid`s intact; `backups.test.tsx` + `app.test.tsx` green; dual-theme verified. |
| **P4 — App Detail Workspace** | Grouped 6-section workspace (if D3 approved) or refined 9-tab underline bar + legacy `?tab=` compatibility; refactor all 9 tabs (`OverviewLifecycle`, `Deployments`, `Runtime`, `Routes`, `Ports`, `Overrides`, `Secrets`, `Logs`, `Backups`) onto shared primitives (`Banner`, `KeyValueTable`, `MetricBar`, `--bg-terminal`). | P2 | `SecretsTab` write-only invariant; `LogsTab` SSE ring buffer & scroll | All 9 deep-links work; `SecretsTab` strictly write-only; `LogsTab` terminal crisp in Dark & Light; `appDetail.test.tsx` & `observability.test.tsx` green. |
| **P5 — Final QA, Screenshots & Docs** | Full responsive & dual-theme QA pass, FOUC smoke check, CSP/security/hex/palette greps, real Dark/Light screenshots captured to `docs/assets/` (optional uncomment in `README.md`), update `docs/user-manual.md` nav labels & theme toggle section. | P3, P4 | Minor visual seams across breakpoints | Zero build/TS errors; 100% Vitest green; contrast script passes; zero forbidden API/CDN hits; owner sign-off for release. |

---

## Owner Decision Gates (Required Before Any Code Changes)

Please confirm each decision explicitly before Phase P1 begins:

1. **D1 — Theme Persistence & Zero-FOUC Mechanism:**
   - **Recommended:** **Option A** (same-origin `/theme-init.js` + `localStorage["hub_theme"]` only; zero CSP relaxation; update Vitest storage spies to allowlist strictly `"hub_theme"` and reject all other keys).
   - *Alternative:* Option B (cookie + backend `index.html` injection) or Option C (no persistence across reloads).
2. **D2 — Add Dedicated `/overview` Landing Page (`/` instead of redirecting to `/apps`)?**
   - **Recommended:** **Yes**, read-only synthesis from existing `/api/v1/*` endpoints (zero backend changes).
   - *Alternative:* Keep `/` redirecting to `/apps`.
3. **D3 — App Detail Workspace Grouping:**
   - **Recommended:** Group the 9 sections into a calmer **6-section workspace** (`Overview` incl. Runtime summary, `Deployments`, `Configuration` [Overrides / Secrets], `Networking` [Routes / Ports], `Logs`, `Backups`) while keeping **100% compatibility** with all 9 existing `?tab=<id>` query params.
   - *Alternative:* Keep the 9 flat underline tabs as-is.
4. **D4 — Nav Label Refinements:**
   - Approve renaming sidebar labels `Routes` → `Networking` and `Audit Logs` → `Audit Trail` (keeping URLs `/routes` and `/audit-logs` unchanged)?
