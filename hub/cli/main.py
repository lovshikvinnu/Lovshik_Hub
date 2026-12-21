"""CLI parser and entrypoint for ``python -m hub.cli``."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import getpass
from typing import TextIO

from hub.cli.admin import (
    PromptFn,
    run_admin_bootstrap,
    run_admin_rotate_password,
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

    parser.print_help(file=stderr)
    return 2
