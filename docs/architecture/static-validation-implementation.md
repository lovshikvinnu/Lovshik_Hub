# Lovshik Hub — M1 Static Validation Implementation

> **Document Status:** M1 T5 Implementation Reference (`ARC-01`, `ARC-02`, `ARC-03`, `ADR-007`)
>
> **Last Updated:** 2026-12-21

---

## 1. Scope and Isolation Guarantees

The `hub.validation` package implements pure, deterministic static validation for `hub-app.yaml` and its referenced `compose.yaml` prior to registration persistence (`M1 T6`).

- **Zero runtime side effects:** Never invokes `docker`, `docker compose`, subprocesses, shells, Git clones, OCI registry pulls, HTTP requests, database sessions, or audit writes.
- **Deterministic structured errors:** Validation failures raise `RegistrationValidationError`, carrying an aligned `ErrorCode` (`UNSUPPORTED_SCHEMA_VERSION`, `MANIFEST_VALIDATION_FAILED`, `COMPOSE_SECURITY_VIOLATION`, or `INVALID_REQUEST`), HTTP status (`422`), safe summary `detail`, and sorted `ErrorDetail(field, issue)` items suitable for RFC 9457 Problem Details responses.
- **Secret non-disclosure:** Detected secret values are never included in error messages, details, logs, or metadata.

---

## 2. Supported Manifest Schema (`schema_version: "1.0"`)

- **Parser:** PyYAML `SafeLoader` subclass rejecting custom YAML tags, duplicate keys at every nesting level (including mappings inside lists), malformed YAML, empty documents, non-mapping roots, inputs exceeding byte limits, and structures exceeding nesting depth limits.
- **Versioning:** `schema_version` must match `MAJOR.MINOR`; only `"1.0"` is accepted (`UNSUPPORTED_SCHEMA_VERSION` otherwise).
- **Strict schemas (`extra="forbid"`):** Unknown fields at top-level or nested manifest sections are rejected (`MANIFEST_VALIDATION_FAILED`).
- **Identity & Sources:**
  - `app.id`: `^[a-z][a-z0-9-]{1,30}[a-z0-9]$`; rejects reserved IDs (`hub`, `caddy`, `agent`, `system`, `admin`, `api`).
  - `app.source`: `git` (`repository_url` with `https://` or `ssh://`, rejecting `file://`, local paths, and embedded credentials; non-empty `default_ref`) or `oci` (`image` without embedded credentials, `digest` matching `sha256:<64-hex>`).
- **Runtime, Resources & Ports:**
  - `runtime.compose_file`: safe relative path resolving to `compose.yaml` within the trusted project directory.
  - `runtime.internal_port`: strict integer `1..65535` (booleans rejected).
  - `runtime.ports[]`: `name`, `service`, `container_port` (`1..65535`), `protocol` (`tcp` | `udp`), `host_expose_requested` (strict boolean). No `host_port` field is accepted; host exposure is not granted during validation.
  - `runtime.resources`: optional (`memory_mb`, `cpus` both optional positive finite numbers; booleans, `NaN`, `inf`, `0`, negatives rejected; no upper ceilings in M1).
- **Routing, Healthcheck, Env, Storage & Backup:**
  - `routing.enabled`: defaults to `false`; `true` is rejected in M1 to match the `routing_enabled = 0` database invariant.
  - `healthcheck`: `path` starting with `/`, `interval_seconds > 0`, `timeout_seconds > 0`, `retries >= 1`, `start_period_seconds >= 0`, `timeout_seconds < interval_seconds` (upper timeout ceilings deferred to M3).
  - `env`: `defaults` rejects sensitive key names (`PASSWORD`, `SECRET`, `TOKEN`, `PRIVATE_KEY`, `API_KEY`, etc.) and credential signatures (`AGE-SECRET-KEY-`, `BEGIN ... PRIVATE KEY`, `ghp_`, `github_pat_`, auth URIs); `required_secrets` accepts `name` and optional `description` only.
  - `storage`: optional list of unique `(volume, mount_path)` declarations with strict boolean `backup`.
  - `backup`: optional `strategy` in `{"volume_only", "hook_plus_volume", "none"}` and structured `pre_backup_hook` (`service`, non-empty `command` argv list); rejects shell strings, shell wrappers (`sh`/`bash`/`ash`/`zsh` `-c`), and shell metacharacters.

---

## 3. Supported Compose Inspection Grammar (`M1`)

`hub.validation.compose` inspects a security-focused subset of `compose.yaml` rather than reimplementing the full Compose specification:

- **Top-level keys inspected:** `services` (required non-empty mapping containing `runtime.entrypoint_service`), `networks` (optional mapping), `volumes` (optional mapping), `name` (optional non-empty string).
- **Unknown Compose fields policy:** Validated mappings (`services`, per-service objects, `networks`, `volumes`) may carry standard Compose fields outside the specifically inspected security subset (such as `image`, `build`, `command`, `depends_on`, `restart`, `healthcheck`), provided root and service structures are valid mappings and no prohibited security configuration is present. Full Compose schema normalization runs via `docker compose config` inside the deployment execution agent in M3.
- **Per-service security rules (applied to every service):**
  - `privileged`: must be absent or `false`.
  - `network_mode`, `pid`, `ipc`, `cap_add`, `devices`: **rejected unconditionally whenever present**.
  - `security_opt`: rejects confinement-disabling values (`seccomp:unconfined`, `apparmor:unconfined`, `label:disable`, or whitespace/equals variants).
  - `volumes`: accepts only top-level declared named volumes or relative bind mounts whose `os.path.realpath`-resolved source remains strictly inside the canonical trusted application project directory. Unconditionally rejects absolute host paths, `..` traversal escaping the project directory, symlink escapes, Docker/Hub socket paths, sensitive host system paths, anonymous mounts, undeclared named volumes, and ambiguous short/long syntax.
  - `ports`: accepts conservative short (`[host_ip:]host_port:container_port[/proto]`) and long (`target`, optional `published`, `protocol`, `host_ip`, `mode`) mappings only when matching a `runtime.ports[]` declaration (`service`, `container_port`, `protocol`) and never binding host ports `80` or `443`. Ranges, host-port-omitted random bindings (e.g. `"8080"`), and ambiguous syntax are rejected. `expose` is validated as internal container ports only and does not publish host ports.
  - `environment`: accepts mapping or `KEY=VALUE` / `KEY` list items and applies the literal-secret policy without echoing secret values.

---

## 4. Point-in-Time Path Containment & Deferred Features

- **Trusted Project Directory:** Callers supply the trusted application project directory (verified against configured `HUB_PROJECTS_ROOT` when resolving relative bind mounts). Manifest input never overrides the project directory.
- **Point-in-Time Limitation:** Static path and symlink checks inspect the filesystem state at registration validation time only. M3 deployment-time preflight MUST re-verify canonical project root containment and bind-mount targets immediately before running `docker compose`.
- **Deferred Post-M1:** DB registration/uniqueness checks (`T6`), operator overrides & SOPS/age (`M2`), Docker Compose execution & healthcheck timeout ceilings (`M3`), CPU/memory ceiling enforcement (`M4`), and container-scoped backup hook execution (`M5`).
