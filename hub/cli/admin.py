"""Administrative CLI commands for single-admin bootstrap and password rotation."""

from __future__ import annotations

from collections.abc import Callable
import getpass
import sys
from typing import TextIO

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from hub.audit.exceptions import AuditError
from hub.auth.exceptions import (
    AdminAlreadyExistsError,
    AdminNotFoundError,
    AuthPolicyError,
    InactiveAdminError,
)
from hub.auth.password import validate_password, validate_username
from hub.auth.service import bootstrap_admin, rotate_admin_password
from hub.config.settings import Settings, get_settings
from hub.db.engine import create_db_engine, ensure_wal_mode
from hub.db.exceptions import DatabaseInitializationError
from hub.db.session import create_session_factory

PromptFn = Callable[[str], str]


def prompt_confirmed_password(prompt_fn: PromptFn = getpass.getpass) -> str:
    """Prompt interactively with masked input for a password and confirmation."""
    password = prompt_fn("Password: ")
    validated = validate_password(password)
    confirmation = prompt_fn("Confirm password: ")
    if validated != confirmation:
        raise AuthPolicyError("Password confirmation does not match.")
    return validated


def run_admin_bootstrap(
    username: str,
    *,
    settings: Settings | None = None,
    prompt_fn: PromptFn = getpass.getpass,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Create the initial local administrator account interactively."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    try:
        valid_username = validate_username(username)
        password = prompt_confirmed_password(prompt_fn=prompt_fn)
    except AuthPolicyError as exc:
        print(f"Error: {exc}", file=err)
        return 1

    try:
        active_settings = get_settings() if settings is None else settings
        engine = create_db_engine(active_settings.database_url)
    except (ValueError, DatabaseInitializationError) as exc:
        print(f"Error: {exc}", file=err)
        return 1

    try:
        ensure_wal_mode(engine)
        session_factory = create_session_factory(engine)
        with session_factory() as db:
            try:
                user = bootstrap_admin(
                    db,
                    username=valid_username,
                    password=password,
                )
                db.commit()
            except AdminAlreadyExistsError as exc:
                db.rollback()
                print(f"Error: {exc}", file=err)
                return 1
            except IntegrityError:
                db.rollback()
                print(
                    "Error: An admin user already exists. Use "
                    "'python -m hub.cli admin rotate-password --username <username>' "
                    "to rotate its password.",
                    file=err,
                )
                return 1
            except (AuthPolicyError, AuditError, SQLAlchemyError) as exc:
                db.rollback()
                print(f"Error: Failed to bootstrap admin account ({type(exc).__name__}).", file=err)
                return 1
    except DatabaseInitializationError as exc:
        print(f"Error: {exc}", file=err)
        return 1
    finally:
        engine.dispose()

    print(f"Bootstrapped admin user '{user.username}'.", file=out)
    return 0


def run_admin_rotate_password(
    username: str,
    *,
    settings: Settings | None = None,
    prompt_fn: PromptFn = getpass.getpass,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Rotate an active admin's password and revoke all existing sessions."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr

    try:
        valid_username = validate_username(username)
        new_password = prompt_confirmed_password(prompt_fn=prompt_fn)
    except AuthPolicyError as exc:
        print(f"Error: {exc}", file=err)
        return 1

    try:
        active_settings = get_settings() if settings is None else settings
        engine = create_db_engine(active_settings.database_url)
    except (ValueError, DatabaseInitializationError) as exc:
        print(f"Error: {exc}", file=err)
        return 1

    try:
        ensure_wal_mode(engine)
        session_factory = create_session_factory(engine)
        with session_factory() as db:
            try:
                user, revoked_count = rotate_admin_password(
                    db,
                    username=valid_username,
                    new_password=new_password,
                )
                db.commit()
            except (AdminNotFoundError, InactiveAdminError, AuthPolicyError) as exc:
                db.rollback()
                print(f"Error: {exc}", file=err)
                return 1
            except (AuditError, SQLAlchemyError) as exc:
                db.rollback()
                print(f"Error: Failed to rotate admin password ({type(exc).__name__}).", file=err)
                return 1
    except DatabaseInitializationError as exc:
        print(f"Error: {exc}", file=err)
        return 1
    finally:
        engine.dispose()

    print(
        f"Rotated password for admin user '{user.username}' "
        f"(revoked {revoked_count} session(s)).",
        file=out,
    )
    return 0
