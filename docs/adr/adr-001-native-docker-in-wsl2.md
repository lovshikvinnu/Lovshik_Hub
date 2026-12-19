# ADR-001: Native Docker Engine Inside WSL2 as Container Runtime

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project Owner

---

## Context

Lovshik Hub needs a container runtime to isolate independently developed applications (**Akira**, **Tymora**, **FieldSense**, and future services) on the current Windows 11 + WSL2 Ubuntu 24.04 development workstation, while ensuring a clean, low-friction migration path to a dedicated Linux server.

During the initial workspace audit, neither Docker Engine (in WSL2) nor Docker Desktop (on Windows) was installed. WSL2 Ubuntu 24.04 already runs with `systemd=true` enabled in `/etc/wsl.conf`.

## Decision

Use **Native Docker Engine (and Docker Compose v2 plugin) installed directly inside WSL2 Ubuntu 24.04** as the container runtime.

## Consequences

### Positive
- **Linux Parity:** Identical CLI, socket path (`/var/run/docker.sock`), cgroup behavior, and Compose semantics between WSL2 development and a dedicated Ubuntu server.
- **Lower Overhead:** Avoids Docker Desktop's separate Hyper-V/WSL2 VM wrapper and licensing constraints, preserving RAM within the 7.6 GiB WSL2 budget.
- **Clean Filesystem I/O:** Container builds and volumes stay natively inside WSL2 ext4 storage without Windows/WSL bridge overhead.

### Negative / Trade-offs
- Docker daemon lifecycle is tied to the WSL2 instance (requires WSL2 to remain running while background containers are active).
- Windows-side terminals cannot invoke `docker` directly unless routed via `wsl` or a configured TCP/SSH context.

## Alternatives Considered
- **Docker Desktop for Windows:** Rejected due to extra memory/VM overhead and Windows-host coupling.
- **Podman:** Viable Linux alternative, but Docker Engine + Compose v2 offers the widest ecosystem compatibility and straightforward server migration.
