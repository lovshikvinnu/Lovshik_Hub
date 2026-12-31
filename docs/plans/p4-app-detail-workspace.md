# Lovshik Hub — P4 Implementation Plan: Application Detail Workspace

> **Status:** Planning-Only — **Awaiting Owner Review & Explicit Implementation Authorization**
> **Design Direction:** *Minimal Premium — Quiet Engineering*
> **Stacked Dependency Chain (Verified Live Before Planning):**
> - `PR #1` (`docs/frontend-redesign-audit-and-plan` @ `ce71216`) → `main` *(OPEN, unmerged — master redesign plan)*
> - `PR #2` (`feat/p1-frontend-foundation-primitives` @ `3fa0128`) → `main` *(OPEN, unmerged — P1 foundation & primitives)*
> - `PR #3` (`feat/p2-shell-telemetry-login` @ `334528a`) → `feat/p1-frontend-foundation-primitives` *(OPEN, unmerged — P2 shell, telemetry & login)*
> - `PR #4` (`feat/p3-global-pages-backups` @ `29b9a86`) → `feat/p2-shell-telemetry-login` *(OPEN, unmerged — P3 global pages & `BackupsPage` split)*
> - **This Plan PR** (`docs/p4-app-detail-workspace-plan`) → `feat/p3-global-pages-backups` *(docs-only)*
>
> **IES Risk Classification:** **Moderate** (multi-surface frontend workspace refactor touching write-only secrets, live SSE logs, destructive lifecycle/purge/rollback/live-restore guards, and deep-link routing; zero backend/DB/API/CSP/auth changes).

---

## 1. Existing Application Detail Architecture Audit

Inspected all 10 files currently powering `/apps/:appId` (**4,216 LOC total**):

| File | LOC | Responsibility | Key Issues Found |
| :--- | ---: | :--- | :--- |
| `src/pages/AppDetailShellPage.tsx` | 305 | Header, breadcrumb, `202` deploy poll & completion banners, 9-tab `role="tablist"` | Flat 9-tab bar creates horizontal crowding; no `aria-controls`/`role="tabpanel"` wiring; hand-rolled deploy/completion banners; raw `"Loading application…"` text instead of skeleton. |
| `src/pages/app-detail/OverviewLifecycleTab.tsx` | 460 | Metadata table, `Deploy`/`Start`/`Stop`/`Restart`, `source_ref` override, Danger Zone (`Unregister`/`Purge`) | Local `formatTs` duplicate (`:10`); 4 hardcoded colors (`:301,:328,:360,:451` — `#dc2626`, `#ca8a04`, `#0c0d0f`, `text-white`); raw `<table>` missing `scope="row"`; inline `notice` div instead of `Banner`; modal mutations close on error instead of surfacing inside dialog. |
| `src/pages/app-detail/DeploymentsTab.tsx` | 350 | Cursor history table, detail slide-over drawer (`effective_config`, SHAs, `image_tags`, `log_tail`), explicit `Rollback` modal | Local `formatTs` duplicate (`:12`); missing `scope="col"`/`scope="row"`; no `CopyButton` on SHAs/IDs; `log_tail` uses `bg-canvas` instead of `--bg-terminal`. |
| `src/pages/app-detail/RuntimeTab.tsx` | 358 | Container snapshot + 10s live metrics, OOM/Restart Loop tags, CPU/RAM/PIDs/Net I/O, networks, volumes, `503` recovery | Local `formatBytes` (`:16`) & `formatUptime` (`:24`); 6 hardcoded/legacy colors (`bg-rose-500`, `bg-amber-500`, `bg-emerald-500`, `rgba(239,68,68,...)`, `rgba(34,197,94,...)`); raw progress bar instead of `MetricBar`; `observability.test.tsx:386-387` asserts legacy `bg-rose-500`/`bg-amber-500` classes. |
| `src/pages/app-detail/RoutesTab.tsx` | 189 | Scans `routesApi.list` (up to 10×200) for `app_id`, updates route (`enabled`, `subdomain`) | Local `formatTs` duplicate (`:9`); hand-rolled info/success banners; raw `<table>` missing `scope="row"`. |
| `src/pages/app-detail/PortsTab.tsx` | 280 | Tier-2 declared host ports table, Approve/Edit & Revoke modals (`loopback`/`lan`/`vpn`/`all_interfaces`) | Hardcoded `hover:bg-[#dc2626]` / `text-white` (`:272`); missing `scope="col"`; hand-rolled info banner; `Revoke` modal lacks in-modal error display. |
| `src/pages/app-detail/OverridesTab.tsx` | 590 | Tier-1 limits rail, 3-tier diff table, sparse editor + dynamic env rows, `409` `Reload latest`, Reset modal, collapsible cursor Version History | Local `formatTs` duplicate (`:23`); hardcoded `hover:bg-[#dc2626]` / `text-white` (`:581`); hand-rolled banners; missing `scope="col"`; `Version History` toggle missing `aria-expanded`; `Reset` modal lacks in-modal error display. |
| `src/pages/app-detail/SecretsTab.tsx` | 431 | Strictly write-only SOPS+`age` status strip, key status table, `type="password"` upsert form (clears on submit & unmount), Delete modal | Hardcoded `hover:bg-[#dc2626]` / `text-white` (`:422`); hand-rolled banners; missing `scope="col"`; `Delete` modal lacks in-modal error display. *(Write-only invariants are solid and must stay untouched.)* |
| `src/pages/app-detail/LogsTab.tsx` | 617 | Historical (`getAppLogs`) + Live SSE (`EventSource`, `withCredentials: true`, heartbeat, `end`, error probe for `401`/`503`, backoff retry, 5,000-line ring buffer, pause/resume, auto-scroll, clear, download) | Hardcoded `rgba(234,179,8,...)` (`:570`); viewport uses `bg-canvas` instead of dedicated `--bg-terminal` token; hand-rolled `streamNotice` div; large single file (good candidate for light helper extraction, keeping SSE hook behavior intact). |
| `src/pages/app-detail/BackupsTab.tsx` | 636 | Backup volumes, `Backup App Now`, `pre_backup_hook` SHA-256 approval & drift detection, app backups & restores tables, Approve/Revoke/Drill/Live Restore modals | **17 hardcoded tokens across app-detail** include `:306` (`rgba(34,197,94,...)`) and `:537,:624` (`#dc2626`/`text-white`); local `formatBytes` (`:10`); **`restoreMutation.onSuccess` (`:128-137`) does not reset `stopAppFirst`/`skipSafetyBackup`**; `actionError` renders behind open modals instead of inside them; missing `scope="col"`; `Application Backups` / `Application Restore Jobs` have no `CursorLoadMore` pagination despite `limit: 20` API support (honestly note if `has_more` or add `CursorLoadMore`). |

### Quantitative Audit Summary
- **Hardcoded colors / legacy palette classes:** **17 lines** across 7 tab files (`BackupsTab`, `LogsTab`, `OverridesTab`, `OverviewLifecycleTab`, `PortsTab`, `RuntimeTab`, `SecretsTab`).
- **Duplicated formatting helpers:** **7 local functions** (`formatTs` ×4, `formatBytes` ×2, `formatUptime` ×1) already covered by P1's `src/lib/format.ts`.
- **Unused P1 primitives in App Detail:** `Banner`, `KeyValueTable`, `MetricBar`, `Skeleton`/`SkeletonRows`, `CopyButton`.
- **Real safety/UX gaps found (pre-existing, fix in P4):**
  1. `BackupsTab.tsx:128-137`: `stopAppFirst` and `skipSafetyBackup` not reset on `restoreMutation.onSuccess` (reset on `Live Restore` click only).
  2. `BackupsTab.tsx:168`: modal mutation errors render behind open modal scrim instead of inside the dialog.
  3. `BackupsTab.tsx:41-61`: app backup/restore lists fetch `limit: 20` with no `CursorLoadMore` or truncation hint.
  4. `AppDetailShellPage.tsx:251-278`: tabs lack `id`/`aria-controls`/`role="tabpanel"` wiring.
  5. `OverridesTab.tsx:459`: `Version History` disclosure button lacks `aria-expanded` / `aria-controls`.
  6. Table `<th>` elements across all tab tables lack `scope="col"` / `scope="row"`.

---

## 2. Current Nine-Tab Identifier & Route Compatibility Map

All URLs sit under `/apps/:appId` (`App.tsx:35`):

| Current `?tab=` Value | Current Label | Current Component | Existing Test References |
| :--- | :--- | :--- | :--- |
| *(omitted / invalid)* | `Overview` | `OverviewLifecycleTab` | `appDetail.test.tsx:148,589` |
| `overview` | `Overview` | `OverviewLifecycleTab` | Default fallback |
| `deployments` | `Deployments` | `DeploymentsTab` | `appDetail.test.tsx:222` |
| `runtime` | `Runtime` | `RuntimeTab` | `appDetail.test.tsx:274` |
| `routes` | `Routes` | `RoutesTab` | `appDetail.test.tsx:351` |
| `ports` | `Ports` | `PortsTab` | `appDetail.test.tsx:369` (`getByRole("tab", { name: "Ports" })`) |
| `overrides` | `Overrides` | `OverridesTab` | `appDetail.test.tsx:443` |
| `secrets` | `Secrets` | `SecretsTab` | `appDetail.test.tsx:523` |
| `logs` | `Logs` | `LogsTab` | Direct deep-link; `observability.test.tsx` renders `LogsTab` directly |
| `backups` | `Backups` | `BackupsTab` | `appDetail.test.tsx:603`; `backups.test.tsx` renders `BackupsTab` directly |

---

## 3. Proposed Six-Section Navigation & Legacy `?tab=` Mapping

Approved decision **D3** groups the 9 views into **6 top-level workspace sections** with segmented sub-navigation where appropriate, preserving **100% of all 9 `?tab=` identifiers** and keeping URLs deterministic:

| Top-Level Section (`role="tab"`) | Sub-View / Segmented Control | Accepted `?tab=` Query Values | Canonical URL Written on Click | Behavior Notes |
| :--- | :--- | :--- | :--- | :--- |
| **1. Overview** | Metadata & Lifecycle + inline **Live Runtime** section (`#runtime`) + Danger Zone | *(none)*, *(unknown)*, `overview`, `runtime` | `?tab=overview` (or `?tab=runtime` when jumping directly to Runtime) | `?tab=runtime` renders Overview and scrolls/focuses the Live Runtime section header (`scrollIntoView` honoring `prefers-reduced-motion`). |
| **2. Deployments** | Single view (+ slide-over provenance drawer) | `deployments` | `?tab=deployments` | Unchanged deep-link; `Inspect deployment` banner action jumps straight to `?tab=deployments` and opens the drawer. |
| **3. Configuration** | Segmented `role="tablist"`: **`Overrides`** \| **`Secrets`** | `overrides`, `secrets` | `?tab=overrides` / `?tab=secrets` | Clicking `Configuration` opens `Overrides` (or restores last active sub-tab in component state while writing the exact canonical `?tab=` value). |
| **4. Networking** | Segmented `role="tablist"`: **`Routes`** \| **`Ports`** | `routes`, `ports` | `?tab=routes` / `?tab=ports` | Preserves `getByRole("tab", { name: "Ports" })` and `getByRole("tab", { name: "Routes" })`! |
| **5. Logs** | Single integrated terminal view (`Historical` \| `Live`) | `logs` | `?tab=logs` | Unmounts `EventSource` cleanly when leaving `Logs`. |
| **6. Backups** | Single view (volumes, hook approval, app backups/restores) | `backups` | `?tab=backups` | Unchanged deep-link. |

**Key Mapping Rule:** Never discard or rename legacy `?tab=` values (`runtime`, `overrides`, `secrets`, `routes`, `ports`). `resolveWorkspaceState(rawTab)` returns `{ section, configSubTab, networkSubTab, focusRuntime }`.

---

## 4. Detailed Section-by-Section Redesign Specification

### Shared Shell (`AppDetailShellPage.tsx`)
- Breadcrumb (`Apps / <app_id>`), `h1` app name, mono metadata (`GIT · manifest v1.0`), `desired` + `actual` `StateBadge`s.
- Loading state: geometry-matched header + `SkeletonBar` + `SkeletonRows` (no raw `"Loading application…"` jump).
- `202` active deployment poll and completion banners converted to P1 `<Banner>` (`info`, `healthy`, `critical`) with `Inspect deployment` and dismiss actions.
- Primary underline `role="tablist"` with exactly **6 top-level `role="tab"` items**, full `ArrowLeft` / `ArrowRight` / `Home` / `End` roving `tabIndex`, `aria-controls`, and paired `role="tabpanel"` with `aria-labelledby`.

### Section 1: Overview (`OverviewLifecycleTab` + `RuntimeTab` composed cleanly)
- Top 2-column grid (`lg:grid-cols-2`):
  - **Application Metadata:** P1 `<KeyValueTable>` (`Source URL`, `Source Ref`, `Ingress Subdomain`, `Created`, `Updated`, `Description`) + `<CopyButton>` on `Source URL`.
  - **Lifecycle Controls:** Optional `source_ref` override (Git apps only) + `Deploy` (primary mineral-green), `Start`, `Stop` (confirmation modal with `.ui-btn-warning-solid`), `Restart`. Disabled state cleanly matches `isDeploymentActive || busyAction !== null`.
- **Live Runtime** (`id="runtime"`, `tabIndex={-1}`): Composes `RuntimeTab` seamlessly below the top grid with a section heading & `Refresh` button:
  - Uses `<MetricBar>` (`data-testid="mem-bar-..."`, `data-tone="healthy|warning|critical"`) instead of inline `bg-rose-500`/`bg-amber-500`/`bg-emerald-500`.
  - Semantic `--status-critical-*` tags for `OOM Killed` / `Restart Loop`; `--status-healthy-*` chip for `hub_ingress` network.
  - Graceful `503 AGENT_UNAVAILABLE` `<EmptyState>` with `Retry` (never hides metadata or lifecycle controls above it!).
  - Partial metrics `503` `<Banner tone="warning">` preserves runtime snapshot.
- **Danger Zone:** Quiet hairline panel with `border-l-2 border-l-[var(--status-critical)]`, `Unregister` (`.ui-btn-danger`, explicitly states volumes & SOPS secrets are preserved), and `Purge` (`.ui-btn-danger-solid`, retains typed `app_id`, volume-destroy checkbox, `remove_secrets` default `false`, required reason).

### Section 2: Deployments (`DeploymentsTab`)
- Flat history table with `scope="col"`, `SkeletonRows` while loading, `EmptyState` with guidance, `CursorLoadMore`.
- Slide-over detail drawer (`Modal drawer`) using `<KeyValueTable>` for provenance fields (`source_revision`, `rollback_of_deployment_id`, `manifest_sha256`, `compose_sha256`, `override_sha256`, `config_override_version`, `clamped_fields`), `<CopyButton>` on SHAs, and `--bg-terminal` viewport for `log_tail`.
- Explicit `Rollback` confirmation modal (unchanged semantics: creates new deployment record, never automatic).

### Section 3: Configuration (`Overrides` | `Secrets`)
- Sub-navigation segmented `role="tablist"` (`aria-label="Configuration sections"`): **`Overrides`** (`?tab=overrides`) | **`Secrets`** (`?tab=secrets`).
- **`OverridesTab`:** `<Banner>` for `pending_redeploy` and `clamped_fields`; `gap-px bg-hairline` 5-cell Tier-1 limits rail; 3-tier diff table with `scope="col"`; sparse editor + dynamic env rows; `409` `Reload latest` recovery; Reset modal (`.ui-btn-danger-solid`, in-modal `<ProblemAlert>`); collapsible `Version History` with `aria-expanded` + `aria-controls` + `CursorLoadMore`.
- **`SecretsTab`:** **Strictly write-only invariant unchanged** (zero previews, dots, lengths, hashes, or storage writes). `<Banner>` for SOPS+`age` note, `missing_required`, and `pending_redeploy`; `gap-px` 3-cell readiness strip; key status table (`scope="col"`); `type="password"` `autoComplete="new-password"` upsert form cleared on submit & unmount; Delete modal (`.ui-btn-danger-solid`, warns when removing required key, in-modal `<ProblemAlert>`).

### Section 4: Networking (`Routes` | `Ports`)
- Sub-navigation segmented `role="tablist"` (`aria-label="Networking sections"`): **`Routes`** (`?tab=routes`) | **`Ports`** (`?tab=ports`).
- **`RoutesTab`:** `<Banner tone="info">` noting `running_healthy` requirement; `<KeyValueTable>` for current route state; update form (`enabled` checkbox + `subdomain` DNS label); `lib/format.ts` timestamps.
- **`PortsTab`:** `<Banner tone="info">` noting Tier-2 approval & next-deploy effect; ports table (`scope="col"`); Approve/Edit modal (preserves `SCOPE_DEFAULTS` & reserved ports note); Revoke modal (`.ui-btn-danger-solid`, in-modal `<ProblemAlert>`).

### Section 5: Logs (`LogsTab`)
- Single integrated terminal frame with dedicated **`--bg-terminal`** viewport (crisp dark surface in dark mode; calm neutral `#f2f4f2` in light mode — never a jarring black box on light mode!).
- Hairline toolbar (Historical/Live toggle, service/stream/tail/text filters, live status dot, Refresh / Pause / Resume, Auto-scroll, Clear, Download).
- Status footer (`lines`, `"Showing newest 5,000 lines"`, `"Last heartbeat:"`, `"buffer max 5,000"`).
- `trunc` badge uses `--status-warning-border` / `--status-warning-bg` (zero hardcoded `rgba`).
- Preserves SSE lifecycle verbatim (`withCredentials: true`, dedupe by `lastEventId`, heartbeat, `end`, `401`/`503` probe, backoff retry, 5,000-line ring buffer, `Jump to bottom`, clean unmount close).

### Section 6: Backups (`BackupsTab`)
- Backup Volumes panel + `Backup App Now` button with visible `hookBlockedReason` `<Banner tone="warning">` when blocked.
- Pre-Backup Hook Approval panel with `<Banner tone="critical">` (`hook_validation_error`), `<Banner tone="warning">` (`Drift Detected` + Approved/Manifest SHAs with `<CopyButton>`), semantic `allowlisted` chip (`--status-healthy-*`), read-only argv chips.
- Application Backups & Restore Jobs tables (`scope="col"`, `lib/format.ts`, `CursorLoadMore` pagination using existing cursor metadata so older snapshots remain reachable).
- Modals (`Approve Hook`, `Revoke Approval`, `Drill` / `Live Restore`): `.ui-btn-danger-solid`, **in-modal `<ProblemAlert>`** (clearing `actionError` on open), and **resetting `stopAppFirst` + `skipSafetyBackup` on `restoreMutation.onSuccess`**.

---

## 5. Existing Functionality Preservation Matrix

| Capability | API Endpoint / Method | Payload & Safety Contract Preserved? |
| :--- | :--- | :--- |
| Load app & poll deployment | `GET /api/v1/apps/{appId}`, `GET /api/v1/deployments/{id}` | Yes — 2s polling stops on `succeeded`/`failed`, invalidates all 7 query keys |
| Deploy / Start / Stop / Restart | `POST /api/v1/apps/{appId}/{deploy,start,stop,restart}` | Yes — optional `source_ref` on Git deploy; Stop confirmation modal |
| Unregister / Purge | `DELETE /api/v1/apps/{appId}`, `POST /api/v1/apps/{appId}/purge` | Yes — Unregister preserves volumes & secrets; Purge requires exact `app_id`, volume checkbox, reason; `remove_secrets` defaults `false` |
| Deployments list / detail / rollback | `GET .../deployments`, `GET /deployments/{id}`, `POST .../rollback` | Yes — cursor pagination, provenance drawer, explicit rollback confirmation |
| Runtime & Metrics | `GET .../runtime`, `GET .../metrics` | Yes — 10s polling, `503` fallback, OOM/Restart Loop tags |
| Route lookup & update | `GET /api/v1/routes`, `PUT .../route` | Yes — up to 10×200 scan, sends `subdomain` only when changed |
| Tier-2 Ports | `GET .../ports`, `PUT/DELETE .../ports/{name}/approval` | Yes — `SCOPE_DEFAULTS`, reserved-port hint, required reason |
| Overrides | `GET/PUT/DELETE .../overrides`, `GET .../overrides/history` | Yes — sparse payload, `expected_version`, `409` reload recovery, cursor history |
| Write-Only Secrets | `GET/PUT .../secrets`, `DELETE .../secrets/{key}` | Yes — zero reads/previews/storage, `autoComplete="new-password"`, cleared on submit & unmount, required-key delete warning |
| Logs (Historical + Live SSE) | `GET .../logs`, `EventSource .../logs/stream` | Yes — `withCredentials: true`, dedupe, backoff, 5,000-line ring cap, probe `401`/`503`, download |
| App Backups & Hook Approval | `GET .../backup-hooks`, `POST .../approve`, `DELETE .../{id}`, `POST /backups`, `GET /backups`, `GET /backups/restores`, `POST /backups/{id}/restore` | Yes — exact `expected_sha256`, drift detection, Layer 2 typed `backup_id` + `app_id` + overwrite + reason, `stop_app_first`/`skip_safety_backup` flags |

---

## 6. Component Extraction & Reuse Plan

- **Reuse existing P1 primitives directly (zero new npm packages):** `Banner`, `KeyValueTable`, `MetricBar`, `Skeleton`/`SkeletonRows`/`SkeletonBar`, `CopyButton`, `Modal`, `ProblemAlert`, `CursorLoadMore`, `EmptyState`, `StateBadge`, and `src/lib/format.ts` (`formatTimestamp`, `formatBytes`, `formatUptime`).
- **One tiny local helper component (optional, strictly inside `src/pages/app-detail/`):**
  - `SubSectionTabs.tsx` (~55 LOC): Reusable accessible segmented `role="tablist"` (`ArrowLeft`/`ArrowRight`/`Home`/`End`, roving `tabIndex`, `aria-controls`) shared by `Configuration` (`Overrides` \| `Secrets`) and `Networking` (`Routes` \| `Ports`).
- **Keep `LogsTab.tsx` focused:** Extract only the pure SSE/log formatting helpers if beneficial for readability; do **not** alter `EventSource` timing/backoff/dedupe semantics.
- **Keep `BackupsTab.tsx` readable:** Optionally split modals into `AppBackupModals.tsx` if helpful (< 350 LOC per file).
- **Zero edits** to `src/components/*` (except if a genuinely missing optional prop arises), `src/theme/*`, `src/auth/*`, `src/api/*`, or `src/App.tsx`.

---

## 7. Responsive & Accessibility Plan

- **Viewport Matrix (Dark & Light):** `390×844`, `768×1024`, `1280×720`, `1440×900` — zero page-level horizontal overflow (`scrollWidth === innerWidth`).
- **Tab bars:** Primary 6-section underline `role="tablist"` and inner `SubSectionTabs` use `whitespace-nowrap overflow-x-auto` so narrow mobile viewports never crush labels; full `ArrowLeft`/`ArrowRight`/`Home`/`End` + roving `tabIndex` + `aria-controls` / `role="tabpanel"`.
- **Tables & forms:** Add `scope="col"` on every table header and use `KeyValueTable` (`scope="row"`) on metadata blocks; label every input/select/textarea explicitly; add `aria-expanded` + `aria-controls` on `OverridesTab` Version History toggle.
- **Focus & deep-link `?tab=runtime`:** Focus moves cleanly to the Runtime section heading (`tabIndex={-1}`) with `scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth" })`.
- **Theme parity:** Replace all 17 hardcoded color/hex/`rgba`/legacy palette strings; use `--bg-terminal` for `LogsTab` and `DeploymentsTab` `log_tail` so light mode looks cohesive rather than harsh pitch-black.
- **Reduced motion:** Honor `prefers-reduced-motion: reduce` (already enforced globally in `index.css`).

---

## 8. Test Strategy & Regression Coverage

- **Existing suites to update atomically with the refactor (no assertions weakened or deleted):**
  - `src/__tests__/appDetail.test.tsx`:
    - Update `:585-635` from 9 flat top-level `role="tab"` items to **6 top-level sections** (`Overview`, `Deployments`, `Configuration`, `Networking`, `Logs`, `Backups`) + keyboard nav across all 6.
    - Add explicit tests verifying **all 9 legacy `?tab=` deep links** open the right section & sub-tab (`overview`, `runtime`, `deployments`, `overrides`, `secrets`, `routes`, `ports`, `logs`, `backups`).
    - Keep `getByRole("tab", { name: "Ports" })` working via `SubSectionTabs` inside `Networking`.
    - Add `Configuration` (`Overrides` ↔ `Secrets`) & `Networking` (`Routes` ↔ `Ports`) sub-tab keyboard switching tests.
    - Keep **strict write-only Secrets test** asserting zero web storage writes (`localStorage`/`sessionStorage`), password input clearing, and `missing_required` alert.
  - `src/__tests__/observability.test.tsx`:
    - Update `:386-387` (`bg-rose-500` / `bg-amber-500`) to assert `MetricBar`'s semantic `data-tone="critical"` / `data-tone="warning"` (atomic with `RuntimeTab.tsx` refactor).
    - Keep all `LogsTab` historical/live SSE/ring-buffer tests passing unchanged.
  - `src/__tests__/backups.test.tsx`:
    - Keep `BackupsTab` hook drift, approve SHA-256, and revoke assertions passing.
    - Add regression test verifying `stopAppFirst` / `skipSafetyBackup` reset on restore completion and in-modal error display.
- **Verification gates:**
  1. `npm run build` (`tsc --noEmit && vite build`).
  2. Full `vitest run` (all 7 test files).
  3. Security/CSP/storage/hardcoded-color scans (0 hits across `AppDetailShellPage.tsx` and `app-detail/*.tsx`).
  4. Real headless Edge CDP overflow sweep (`6 sections × 4 viewports × 2 themes`) + manual screenshot inspection of both themes including `Logs` (`--bg-terminal`), `Configuration / Secrets`, `Overview` with live Runtime + `503` degraded state, and `Backups` hook drift / modal.

---

## 9. IES Risk Assessment

| Risk | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- |
| Breaking legacy `?tab=` bookmarks or docs links | Medium | Medium | Explicit resolver mapping table + dedicated Vitest coverage for all 9 `?tab=` params. |
| Accidental regression in `SecretsTab` write-only invariant | Low | Critical | Keep state/submit/unmount clearing logic unchanged; keep existing storage-spy test strict; manual review of `SecretsTab` diff. |
| Breaking `LogsTab` SSE lifecycle, dedupe, or 5,000-line cap | Medium | High | Preserve SSE `useEffect` logic verbatim (style/token/`--bg-terminal` changes only); rely on full existing `observability.test.tsx` SSE tests. |
| Accidental weakening of destructive guards (`Purge`, `Rollback`, `Live Restore`, `Reset`, `Revoke`) | Low | Critical | Keep every typed confirmation, checkbox, and required reason intact; add `stopAppFirst`/`skipSafetyBackup` reset fix in `BackupsTab`; verify in tests. |
| Stacked PR merge conflict / drift | Low | Medium | Keep P4 strictly branched off `feat/p3-global-pages-backups` (`29b9a86`); zero edits outside `frontend/`. |

---

## 10. Proposed Implementation Milestones & PR Boundaries

Keep P4 as **one focused stacked PR** targeting `feat/p3-global-pages-backups` (or merge-ready once P1–P3 land), organized into **5 clean, reviewable commits**:

1. **`feat(ui): P4 group AppDetailShellPage into 6-section workspace with legacy ?tab= mapping`** — `AppDetailShellPage.tsx`, `SubSectionTabs.tsx` (6 top-level tabs, `role="tabpanel"`, `aria-controls`, all 9 `?tab=` deep links, `Banner`, skeleton header).
2. **`feat(ui): P4 refactor Overview, Runtime, and Deployments onto shared primitives`** — `OverviewLifecycleTab.tsx`, `RuntimeTab.tsx`, `DeploymentsTab.tsx` (compose Runtime inside Overview, `MetricBar`, `KeyValueTable`, `CopyButton`, `--bg-terminal` `log_tail`, zero hardcoded colors, `lib/format.ts`).
3. **`feat(ui): P4 refactor Configuration (Overrides, Secrets) and Networking (Routes, Ports)`** — `OverridesTab.tsx`, `SecretsTab.tsx`, `RoutesTab.tsx`, `PortsTab.tsx` (`Banner`, `KeyValueTable`, `scope="col"`, `aria-expanded` on Version History, zero hardcoded colors, write-only Secrets preserved).
4. **`feat(ui): P4 polish LogsTab (--bg-terminal) and BackupsTab (safety resets, pagination, modals)`** — `LogsTab.tsx`, `BackupsTab.tsx` (plus optional `AppBackupModals.tsx`).
5. **`test(ui): P4 workspace navigation, legacy ?tab= compatibility, MetricBar tone, and Backups regression tests`** — `appDetail.test.tsx`, `observability.test.tsx`, `backups.test.tsx`.

---

## 11. Explicit Out-of-Scope List

- **No** backend (`hub/`), database (`alembic/`), API contract, or RFC 9457 error code changes.
- **No** auth, session cookie, CSRF, CSP, Caddy, systemd, or firewall changes.
- **No** modifications to P1, P2, or P3 pages (`OverviewPage`, `AppsOverviewPage`, `RoutesPage`, `SystemStatusPage`, `AuditLogsPage`, `backups/*`, `AppShell`, `HostTelemetryBar`, `LoginPage`).
- **No** new runtime npm dependencies or external fonts/CDNs.
- **No** P5 items (documentation updates to `docs/user-manual.md`, README screenshots capture, final release QA).
- **No** auto-deploy, auto-rollback, or weakening of any destructive confirmation guard.
