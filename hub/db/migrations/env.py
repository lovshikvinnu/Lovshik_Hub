"""Alembic migration environment for Lovshik Hub."""

from __future__ import annotations

from logging.config import fileConfig
import os
from pathlib import Path

from alembic import context
from sqlalchemy.engine.url import URL

from hub.db.base import Base
from hub.db.engine import create_db_engine, resolve_sqlite_db_path
import hub.db.models  # noqa: F401  # Register all ORM models on Base.metadata.

target_metadata = Base.metadata


def resolve_migration_database_url(
    cfg: object | None = None,
    *,
    environ: dict[str, str] | os._Environ[str] | None = None,
) -> str:
    """Resolve the database URL using strict M1 precedence.

    Precedence:
    1. Explicit programmatic override (`config.attributes["database_url"]`) or CLI
       `-x database_url=...`. Never inferred from `sqlalchemy.url`.
    2. `HUB_DATABASE_URL` environment variable when set and non-empty.
    3. `alembic.ini` fallback (`sqlalchemy.url`).
    """
    active_cfg = context.config if cfg is None else cfg
    attributes = getattr(active_cfg, "attributes", None) or {}
    if "database_url" in attributes and attributes["database_url"] is not None:
        return str(attributes["database_url"])

    try:
        x_args = context.get_x_argument(as_dictionary=True)
    except (AttributeError, NameError):
        x_args = {}
    if "database_url" in x_args and x_args["database_url"] is not None:
        return str(x_args["database_url"])

    env_source = os.environ if environ is None else environ
    env_url = env_source.get("HUB_DATABASE_URL")
    if env_url is not None and env_url.strip():
        return env_url

    ini_url = active_cfg.get_main_option("sqlalchemy.url")
    if ini_url is None or not ini_url.strip():
        raise ValueError("Database URL is not configured in overrides, HUB_DATABASE_URL, or alembic.ini.")
    return ini_url


def _resolve_repo_root(cfg: object) -> Path | None:
    attributes = getattr(cfg, "attributes", None) or {}
    repo_root = attributes.get("repo_root")
    return repo_root if isinstance(repo_root, Path) else None


def run_migrations_offline() -> None:
    """Run migrations in offline mode without opening a database connection."""
    cfg = context.config
    raw_url = resolve_migration_database_url(cfg)
    canonical_path = resolve_sqlite_db_path(raw_url, repo_root=_resolve_repo_root(cfg))
    canonical_url = URL.create(drivername="sqlite", database=str(canonical_path))

    context.configure(
        url=canonical_url.render_as_string(hide_password=True),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in online mode using the approved SQLite engine setup.

    Note: WAL initialization is intentionally excluded from Alembic migrations.
    """
    cfg = context.config
    raw_url = resolve_migration_database_url(cfg)
    connectable = create_db_engine(raw_url, repo_root=_resolve_repo_root(cfg))

    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=True,
                compare_type=True,
            )

            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


def _execute_in_alembic_context() -> None:
    try:
        cfg = context.config
    except (AttributeError, NameError):
        return
    if cfg is None:
        return

    if cfg.config_file_name is not None:
        fileConfig(cfg.config_file_name, disable_existing_loggers=False)

    if context.is_offline_mode():
        run_migrations_offline()
    else:
        run_migrations_online()


_execute_in_alembic_context()
