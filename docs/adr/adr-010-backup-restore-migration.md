# ADR-010: Two-Layer Backup (`Restic`), Restore, and Server Migration Strategy

- **Status:** ACCEPTED
- **Date:** 2026-12-19
- **Deciders:** Project Owner
- **Related:** `ADR-004 (Accepted)`, `ADR-001 (Accepted)`, `docs/architecture/system-architecture.md`

---

## Context

Lovshik Hub must protect both its own control plane metadata (SQLite, `config/`, SOPS secrets) and managed application data across local development and future migration from the WSL2 laptop to a dedicated Linux server.

## Decision

Adopt a **two-layer backup and migration strategy**:
1. **Backup Tooling (`BKP-01 — ACCEPTED`):** Use **`Restic`** for encrypted incremental backups.
2. **Storage Topology (`BKP-02 — ACCEPTED`):** Store backups in a **local backup repository initially** (`data/`); **S3-compatible offsite storage is deferred** until dedicated-server deployment.
3. **Two-Layer Scope:**
   - **Layer 1 (Hub Control Plane):** Consistent snapshot of Hub SQLite database, `config/`, and SOPS-encrypted config secrets (excluding `age` private keys from shared backup archives or managing key recovery separately).
   - **Layer 2 (Application Data):** Per-app Docker volume backups paired with optional manifest-declared `pre_backup_hook` execution for database consistency.
4. **Host Hosting Parity (`SYS-01 — ACCEPTED`):** Run Hub as a host-native service during WSL2 development and as a `systemd`-managed service on dedicated Linux production, keeping host-specific domains/TLS/storage externalized from app manifests.

## Consequences

### Positive
- Encrypted, deduplicated incremental backups with clean transition from local disk to S3-compatible object storage when moving to a dedicated server.
- Same backup and restore workflow validates disaster recovery locally before production cutover.

### Negative / Trade-offs
- Requires managing Restic repository passphrases and `age` private key backup custody carefully outside the backup target itself.

## Open Implementation Details
- **OPEN IMPLEMENTATION DETAIL (IMP-BKP-01):** Exact Restic retention schedule (`keep-daily`, `keep-weekly`), passphrase storage via host `age`/keyfile, and backup execution privilege separation via the execution agent.
- **OPEN IMPLEMENTATION DETAIL (IMP-BKP-02):** `pre_backup_hook` timeout and failure behavior (abort volume snapshot vs. warn) per application manifest.
