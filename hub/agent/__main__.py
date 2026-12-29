"""CLI entrypoint for the restricted Lovshik Hub execution agent (`python -m hub.agent`).

Plane-separation rule: this module must NEVER import FastAPI, Starlette,
or ``hub.api.*``.
"""

from __future__ import annotations

import logging
from pathlib import Path

from hub.agent.backup import BackupManager, LocalResticRepository, S3ResticRepository
from hub.agent.caddy import CaddyManager
from hub.agent.compose import StackManager
from hub.agent.docker_inspect import DockerInspector
from hub.agent.log_redactor import LineLogRedactor
from hub.agent.logs import LogCollector
from hub.agent.secrets_provider import PerAppSecretLock, SopsAgeSecretProvider
from hub.agent.server import AgentServer, AgentServerConfig, install_signal_handlers
from hub.agent.telemetry import TelemetryCollector
from hub.config.settings import Settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = Settings.from_env()
    config = AgentServerConfig.from_settings(settings)
    repo_root = Path(__file__).resolve().parents[2]
    secret_lock = PerAppSecretLock()
    secret_provider = SopsAgeSecretProvider(
        secrets_dir=settings.sops_secrets_dir,
        sops_binary=settings.sops_binary,
        age_key_file=settings.sops_age_key_file,
        age_recipients=settings.sops_age_recipients,
        forbidden_key_roots=(
            repo_root,
            settings.projects_root,
            settings.agent_runtime_dir,
            settings.sops_secrets_dir,
        ),
        secret_lock=secret_lock,
    )
    inspector = DockerInspector()
    log_redactor = LineLogRedactor.from_settings(settings, repo_root=repo_root)
    log_collector = LogCollector(
        secret_provider=secret_provider,
        log_redactor=log_redactor,
        max_duration_s=settings.log_stream_max_duration_s,
        idle_timeout_s=settings.log_stream_idle_timeout_s,
        heartbeat_s=settings.log_stream_heartbeat_s,
    )
    telemetry_collector = TelemetryCollector(
        data_dir=settings.agent_runtime_dir.parent,
        projects_root=settings.projects_root,
        inspector=inspector,
        cache_ttl_s=settings.telemetry_cache_ttl_s,
        host_memory_reserve_mb=settings.host_memory_reserve_mb,
        memory_budget_mode=settings.memory_budget_mode,
        restart_loop_threshold=settings.restart_loop_threshold,
    )
    caddy_manager = CaddyManager(
        caddy_snippets_dir=settings.caddy_snippets_dir,
        caddy_base_config_path=settings.caddy_base_config_path,
        use_local_certs=(settings.env != "production"),
    )
    stack_manager = StackManager(
        projects_root=settings.projects_root,
        agent_runtime_dir=settings.agent_runtime_dir,
        git_keys_dir=settings.git_keys_dir,
        inspector=inspector,
        secret_provider=secret_provider,
        secret_lock=secret_lock,
        caddy_manager=caddy_manager,
        log_redactor=log_redactor,
        default_memory_mb=settings.default_memory_mb,
        max_memory_mb=settings.max_memory_mb,
        default_cpus=settings.default_cpus,
        max_cpus=settings.max_cpus,
        default_pids_limit=settings.default_pids_limit,
        max_pids_limit=settings.max_pids_limit,
        allow_container_swap=settings.allow_container_swap,
    )
    forbidden_backup_roots = (
        repo_root,
        repo_root / "config",
        repo_root / "data",
        settings.projects_root,
        settings.agent_runtime_dir,
        settings.sops_secrets_dir,
        settings.restic_repository,
        settings.backup_staging_dir,
        settings.backup_restore_drill_dir,
    )
    s3_backend: S3ResticRepository | None = None
    if (
        settings.s3_offsite_enabled
        and settings.s3_endpoint_url is not None
        and settings.s3_bucket is not None
        and settings.s3_credentials_file is not None
    ):
        s3_backend = S3ResticRepository(
            endpoint_url=settings.s3_endpoint_url,
            bucket=settings.s3_bucket,
            prefix=settings.s3_prefix,
            region=settings.s3_region,
            credentials_file=settings.s3_credentials_file,
            forbidden_key_roots=forbidden_backup_roots,
        )
    backup_manager = BackupManager(
        backend=LocalResticRepository(settings.restic_repository),
        password_file=settings.restic_password_file,
        staging_dir=settings.backup_staging_dir,
        restore_drill_dir=settings.backup_restore_drill_dir,
        config_dir=repo_root / "config",
        agent_runtime_dir=settings.agent_runtime_dir,
        helper_image=settings.backup_helper_image,
        hook_timeout_max_s=settings.backup_hook_timeout_max_s,
        hook_output_max_bytes=settings.backup_hook_output_max_bytes,
        cmd_timeout_s=settings.backup_cmd_timeout_s,
        min_free_bytes=settings.backup_min_free_bytes,
        forbidden_key_roots=forbidden_backup_roots,
        env=settings.env,
        secret_provider=secret_provider,
        log_redactor=log_redactor,
        s3_backend=s3_backend,
        s3_password_file=settings.s3_restic_password_file,
    )
    server = AgentServer(
        config=config,
        inspector=inspector,
        stack_manager=stack_manager,
        caddy_manager=caddy_manager,
        secret_provider=secret_provider,
        log_collector=log_collector,
        telemetry_collector=telemetry_collector,
        backup_manager=backup_manager,
    )
    install_signal_handlers(server)
    server.serve_forever()


if __name__ == "__main__":
    main()
