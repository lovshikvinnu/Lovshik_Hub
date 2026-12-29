"""CLI parser and entrypoint for ``python -m hub.cli``."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import getpass
from pathlib import Path
from typing import TextIO

from hub.cli.admin import (
    PromptFn,
    run_admin_bootstrap,
    run_admin_rotate_password,
)
from hub.cli.backup import (
    run_backup_init,
    run_backup_restore_control_plane,
)
from hub.cli.system import (
    DEFAULT_API_SOCKET_PATH,
    DEFAULT_ENV_DIR,
    run_system_check_prod,
)
from hub.config.settings import Settings


def build_parser() -> argparse.ArgumentParser:
    """Build the Lovshik Hub CLI argument parser (forbids plaintext password flags)."""
    parser = argparse.ArgumentParser(
        prog="python -m hub.cli",
        description="Lovshik Hub control-plane administrative CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    admin_parser = subparsers.add_parser(
        "admin",
        help="Single-admin account management.",
    )
    admin_subparsers = admin_parser.add_subparsers(dest="admin_command", required=True)

    bootstrap_parser = admin_subparsers.add_parser(
        "bootstrap",
        help="Create the initial local administrator account interactively.",
    )
    bootstrap_parser.add_argument(
        "--username",
        required=True,
        help="Username for the initial administrator account.",
    )

    rotate_parser = admin_subparsers.add_parser(
        "rotate-password",
        help="Rotate the administrator password and revoke all existing sessions.",
    )
    rotate_parser.add_argument(
        "--username",
        required=True,
        help="Username of the existing active administrator account.",
    )

    backup_parser = subparsers.add_parser(
        "backup",
        help="Restic repository initialization and offline Layer 1 control-plane restore.",
    )
    backup_subparsers = backup_parser.add_subparsers(dest="backup_command", required=True)

    bkp_init_parser = backup_subparsers.add_parser(
        "init",
        help="Initialize the local Restic repository via hub-agent.",
    )
    bkp_init_parser.add_argument(
        "--confirm-init",
        action="store_true",
        default=False,
        help="Explicitly confirm initializing the Restic repository.",
    )

    bkp_restore_parser = backup_subparsers.add_parser(
        "restore-control-plane",
        help="Offline Layer 1 control-plane cutover from a staged backup directory.",
    )
    bkp_restore_parser.add_argument(
        "--stage-id",
        required=True,
        help="Staged restore directory name (stage-<restore_job_id>).",
    )
    bkp_restore_parser.add_argument(
        "--confirm",
        required=True,
        help="Must equal 'hub-control-plane' to proceed.",
    )
    bkp_restore_parser.add_argument(
        "--i-stopped-hub-api",
        action="store_true",
        default=False,
        help="Confirm hub-api is stopped prior to offline SQLite cutover.",
    )

    system_parser = subparsers.add_parser(
        "system",
        help="Read-only host and production readiness checks.",
    )
    system_subparsers = system_parser.add_subparsers(dest="system_command", required=True)

    check_prod_parser = system_subparsers.add_parser(
        "check-prod",
        help="Run non-destructive production pre-flight checks.",
    )
    check_prod_parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        dest="json_output",
        help="Emit compact structured JSON report on stdout.",
    )
    check_prod_parser.add_argument(
        "--strict",
        action="store_true",
        default=False,
        help="Exit 1 when any check returns WARN (in addition to FAIL).",
    )
    check_prod_parser.add_argument(
        "--skip-agent",
        action="store_true",
        default=False,
        help="Skip live AgentClient ping and backup status probes.",
    )
    check_prod_parser.add_argument(
        "--skip-caddy",
        action="store_true",
        default=False,
        help="Skip asserting caddy_reachable from agent ping.",
    )
    check_prod_parser.add_argument(
        "--skip-s3",
        action="store_true",
        default=False,
        help="Skip S3 offsite custody and repository initialization checks.",
    )
    check_prod_parser.add_argument(
        "--env-dir",
        type=Path,
        default=DEFAULT_ENV_DIR,
        help="Directory holding production env files (default: /etc/lovshik-hub).",
    )
    check_prod_parser.add_argument(
        "--api-socket-path",
        type=Path,
        default=DEFAULT_API_SOCKET_PATH,
        help="Path to hub-api Unix domain socket (default: /run/lovshik-hub-web/hub-api.sock).",
    )

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    prompt_fn: PromptFn = getpass.getpass,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Dispatch Lovshik Hub CLI subcommands."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "admin" and args.admin_command == "bootstrap":
        return run_admin_bootstrap(
            args.username,
            settings=settings,
            prompt_fn=prompt_fn,
            stdout=stdout,
            stderr=stderr,
        )

    if args.command == "admin" and args.admin_command == "rotate-password":
        return run_admin_rotate_password(
            args.username,
            settings=settings,
            prompt_fn=prompt_fn,
            stdout=stdout,
            stderr=stderr,
        )

    if args.command == "backup" and args.backup_command == "init":
        return run_backup_init(
            confirm_init=bool(args.confirm_init),
            settings=settings,
            stdout=stdout,
            stderr=stderr,
        )

    if args.command == "backup" and args.backup_command == "restore-control-plane":
        return run_backup_restore_control_plane(
            stage_id=args.stage_id,
            confirm=args.confirm,
            stopped_hub_api=bool(args.i_stopped_hub_api),
            settings=settings,
            stdout=stdout,
            stderr=stderr,
        )

    if args.command == "system" and args.system_command == "check-prod":
        return run_system_check_prod(
            json_output=bool(args.json_output),
            strict=bool(args.strict),
            skip_agent=bool(args.skip_agent),
            skip_caddy=bool(args.skip_caddy),
            skip_s3=bool(args.skip_s3),
            env_dir=args.env_dir,
            api_socket_path=args.api_socket_path,
            settings=settings,
            stdout=stdout,
        )

    parser.print_help(file=stderr)
    return 2
