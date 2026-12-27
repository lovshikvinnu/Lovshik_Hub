"""Trusted project-root and static relative bind-mount path validation."""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath

from hub.schemas.common import ErrorDetail
from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_SOCKET_BASENAMES = frozenset({"docker.sock", "podman.sock", "containerd.sock", "hub.sock"})
_SENSITIVE_SYSTEM_PREFIXES = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/root",
    "/boot",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/var/run",
    "/run",
)


def verify_trusted_projects_root(projects_root: Path | str) -> Path:
    """Verify and return the canonical trusted projects root directory."""
    raw_root = str(projects_root).strip() if isinstance(projects_root, (Path, str)) else ""
    if not raw_root or "\x00" in raw_root:
        raise RegistrationValidationError(
            code=ValidationErrorCode.INVALID_REQUEST,
            detail="Invalid trusted projects root configuration.",
            errors=(
                ErrorDetail(
                    field="projects_root",
                    issue="Trusted projects root must be a valid non-empty path.",
                ),
            ),
        )
    canonical_root = Path(os.path.realpath(raw_root))
    if not canonical_root.exists() or not canonical_root.is_dir():
        raise RegistrationValidationError(
            code=ValidationErrorCode.INVALID_REQUEST,
            detail="Trusted projects root directory does not exist.",
            errors=(
                ErrorDetail(
                    field="projects_root",
                    issue="Trusted projects root does not exist or is not a directory.",
                ),
            ),
        )
    return canonical_root


def verify_trusted_project_dir(
    project_dir: Path | str,
    *,
    projects_root: Path | str | None = None,
) -> Path:
    """Verify and return the canonical application project directory.

    This is a point-in-time static verification check. M3 deployment execution
    must re-verify directory and bind-mount containment immediately before launch.
    """
    if isinstance(project_dir, str):
        raw_dir = project_dir.strip()
        if not raw_dir or "\x00" in raw_dir:
            raise RegistrationValidationError(
                code=ValidationErrorCode.INVALID_REQUEST,
                detail="Invalid application project directory.",
                errors=(
                    ErrorDetail(
                        field="project_dir",
                        issue="Project directory must be a valid non-empty path.",
                    ),
                ),
            )
        candidate = Path(raw_dir)
    elif isinstance(project_dir, Path):
        if not str(project_dir) or "\x00" in str(project_dir):
            raise RegistrationValidationError(
                code=ValidationErrorCode.INVALID_REQUEST,
                detail="Invalid application project directory.",
                errors=(
                    ErrorDetail(
                        field="project_dir",
                        issue="Project directory must be a valid non-empty path.",
                    ),
                ),
            )
        candidate = project_dir
    else:
        raise RegistrationValidationError(
            code=ValidationErrorCode.INVALID_REQUEST,
            detail="Invalid application project directory.",
            errors=(
                ErrorDetail(
                    field="project_dir",
                    issue="Project directory must be a filesystem path.",
                ),
            ),
        )

    canonical_dir = Path(os.path.realpath(candidate))
    if not canonical_dir.exists() or not canonical_dir.is_dir():
        raise RegistrationValidationError(
            code=ValidationErrorCode.INVALID_REQUEST,
            detail="Application project directory does not exist.",
            errors=(
                ErrorDetail(
                    field="project_dir",
                    issue="Configured application project directory does not exist or is not a directory.",
                ),
            ),
        )

    if projects_root is not None:
        raw_root = str(projects_root).strip()
        if not raw_root or "\x00" in raw_root:
            raise RegistrationValidationError(
                code=ValidationErrorCode.INVALID_REQUEST,
                detail="Invalid trusted projects root configuration.",
                errors=(
                    ErrorDetail(
                        field="projects_root",
                        issue="Trusted projects root must be a valid non-empty path.",
                    ),
                ),
            )
        canonical_root = Path(os.path.realpath(raw_root))
        if not canonical_root.exists() or not canonical_root.is_dir():
            raise RegistrationValidationError(
                code=ValidationErrorCode.INVALID_REQUEST,
                detail="Trusted projects root directory does not exist.",
                errors=(
                    ErrorDetail(
                        field="projects_root",
                        issue="Trusted projects root does not exist or is not a directory.",
                    ),
                ),
            )
        if canonical_dir == canonical_root or not canonical_dir.is_relative_to(canonical_root):
            raise RegistrationValidationError(
                code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
                detail="Application project directory escapes trusted projects root.",
                errors=(
                    ErrorDetail(
                        field="project_dir",
                        issue="Application project directory must reside strictly inside the trusted projects root.",
                    ),
                ),
            )

    return canonical_dir


def validate_compose_file_reference(compose_file: str) -> str:
    """Validate that runtime.compose_file points safely to compose.yaml."""
    if not compose_file or "\x00" in compose_file or "\\" in compose_file:
        raise RegistrationValidationError(
            code=ValidationErrorCode.MANIFEST_VALIDATION_FAILED,
            detail="Invalid Compose file reference in manifest.",
            errors=(
                ErrorDetail(
                    field="runtime.compose_file",
                    issue="Compose file reference must be 'compose.yaml'.",
                ),
            ),
        )
    if compose_file.startswith("/") or _WINDOWS_DRIVE_RE.match(compose_file):
        raise RegistrationValidationError(
            code=ValidationErrorCode.MANIFEST_VALIDATION_FAILED,
            detail="Invalid Compose file reference in manifest.",
            errors=(
                ErrorDetail(
                    field="runtime.compose_file",
                    issue="Absolute paths are not allowed for runtime.compose_file.",
                ),
            ),
        )

    posix = PurePosixPath(compose_file)
    if ".." in posix.parts or posix.as_posix() != "compose.yaml":
        raise RegistrationValidationError(
            code=ValidationErrorCode.MANIFEST_VALIDATION_FAILED,
            detail="Invalid Compose file reference in manifest.",
            errors=(
                ErrorDetail(
                    field="runtime.compose_file",
                    issue="runtime.compose_file must reference 'compose.yaml' without directory traversal.",
                ),
            ),
        )
    return "compose.yaml"


def _is_socket_or_sensitive_path(raw_path: str) -> bool:
    normalized = raw_path.strip().replace("\\", "/")
    lowered = normalized.lower()
    if lowered.endswith(".sock") or any(name in lowered for name in _SOCKET_BASENAMES):
        return True
    for prefix in _SENSITIVE_SYSTEM_PREFIXES:
        if lowered == prefix or lowered.startswith(f"{prefix}/"):
            return True
    return False


def validate_bind_mount_source(
    raw_source: str,
    canonical_project_dir: Path,
    *,
    field_path: str,
) -> Path:
    """Validate that a relative bind-mount source stays strictly inside canonical_project_dir."""
    if not isinstance(raw_source, str) or not raw_source or raw_source != raw_source.strip():
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Invalid bind mount volume source.",
            errors=(
                ErrorDetail(
                    field=field_path,
                    issue="Bind mount source must be a valid relative path inside the project directory.",
                ),
            ),
        )

    if "\x00" in raw_source or "\\" in raw_source or _WINDOWS_DRIVE_RE.match(raw_source):
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Invalid bind mount volume source.",
            errors=(
                ErrorDetail(
                    field=field_path,
                    issue="Bind mount source contains unsupported path characters.",
                ),
            ),
        )

    if raw_source.startswith("/"):
        issue = (
            "Socket or sensitive host path mounts are prohibited."
            if _is_socket_or_sensitive_path(raw_source)
            else "Absolute host bind mounts are prohibited."
        )
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Absolute host bind mounts are prohibited.",
            errors=(ErrorDetail(field=field_path, issue=issue),),
        )

    if _is_socket_or_sensitive_path(raw_source):
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Socket mounts are prohibited.",
            errors=(
                ErrorDetail(
                    field=field_path,
                    issue="Socket file mounts are prohibited.",
                ),
            ),
        )

    posix_parts = PurePosixPath(raw_source).parts
    if ".." in posix_parts:
        # Reject any lexical '..' traversal outright so unmaterialized parents cannot disguise escapes.
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Bind mount path traversal is prohibited.",
            errors=(
                ErrorDetail(
                    field=field_path,
                    issue="Relative bind mount must not use '..' path traversal.",
                ),
            ),
        )

    resolved_source = Path(os.path.realpath(canonical_project_dir / raw_source))
    if not resolved_source.is_relative_to(canonical_project_dir):
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Bind mount escapes the application project directory.",
            errors=(
                ErrorDetail(
                    field=field_path,
                    issue="Resolved bind mount path escapes the registered project directory.",
                ),
            ),
        )

    if _is_socket_or_sensitive_path(resolved_source.as_posix()):
        raise RegistrationValidationError(
            code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
            detail="Bind mount targets a prohibited socket or system path.",
            errors=(
                ErrorDetail(
                    field=field_path,
                    issue="Resolved bind mount targets a prohibited socket or sensitive system path.",
                ),
            ),
        )

    return resolved_source
