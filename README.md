# Lovshik Hub

Self-hosted, single-admin control plane for deploying, routing, securing, monitoring, and backing up Docker Compose applications.

## Documentation

- **[User & Operator Manual (`v1.0.0`)](docs/user-manual.md)** — overview, WSL2 local startup/shutdown, dashboard walkthrough (all pages & 9 app detail tabs), onboarding cheat sheet, CLI reference, and common troubleshooting fixes.

### Runbooks

- **[WSL2 Local Ingress & Operator Guide](docs/runbooks/wsl2-local-ingress.md)** — local `SOPS + age` setup, `hub-caddy` `*.localhost` TLS, and Windows CA trust.
- **[Backup, Restore & Disaster Recovery](docs/runbooks/backup-and-dr.md)** — Layer 1/Layer 2 Restic backups, drills, pruning, offline recovery, and S3-compatible offsite replication.
- **[Production Migration & Cutover](docs/runbooks/production-migration.md)** — WSL2 to dedicated Ubuntu 24.04 `systemd` + `Caddyfile.prod` + firewall cutover and rollback.
