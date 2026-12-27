"""Pure static validation facade for hub-app.yaml and compose.yaml packages."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from hub.schemas.common import ErrorDetail
from hub.validation.compose import ComposeInspectionSummary, inspect_compose_document
from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode
from hub.validation.paths import verify_trusted_project_dir, verify_trusted_projects_root
from hub.validation.schemas import (
    SUPPORTED_SCHEMA_VERSION,
    ManifestSchema,
    is_valid_schema_version_format,
)
from hub.validation.yaml_parser import parse_safe_yaml_mapping


@dataclass(frozen=True)
class ValidatedRegistrationPackage:
    """Strongly typed result returned when static manifest and Compose checks pass."""

    manifest: ManifestSchema
    compose_summary: ComposeInspectionSummary
    canonical_project_dir: Path | None
    manifest_yaml: str
    compose_yaml: str


def _format_pydantic_loc(loc: tuple[Any, ...]) -> str:
    if not loc:
        return "manifest"
    parts: list[str] = []
    for segment in loc:
        if isinstance(segment, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{segment}]"
            else:
                parts.append(f"[{segment}]")
        else:
            parts.append(str(segment))
    return ".".join(parts)


def _safe_issue_from_pydantic_error(err: dict[str, Any]) -> str:
    err_type = str(err.get("type", ""))
    if err_type == "missing":
        return "Field is required."
    if err_type == "extra_forbidden":
        return "Unknown field is not permitted by manifest schema."
    if err_type == "union_tag_invalid":
        return "Unsupported discriminator value."
    if err_type == "union_tag_not_found":
        return "Missing required discriminator field 'type'."
    if err_type == "enum":
        return "Value is not one of the allowed options."
    if err_type == "value_error":
        ctx = err.get("ctx")
        if isinstance(ctx, dict) and isinstance(ctx.get("error"), ValueError):
            return str(ctx["error"])
        msg = str(err.get("msg", "Invalid field value."))
        return msg.removeprefix("Value error, ")
    return "Invalid field value or type."


def _validate_manifest_mapping(parsed_manifest: dict[Any, Any]) -> ManifestSchema:
    raw_version = parsed_manifest.get("schema_version")
    if isinstance(raw_version, str) and is_valid_schema_version_format(raw_version):
        if raw_version != SUPPORTED_SCHEMA_VERSION:
            raise RegistrationValidationError(
                code=ValidationErrorCode.UNSUPPORTED_SCHEMA_VERSION,
                detail=f"Unsupported manifest schema_version '{raw_version}'.",
                errors=(
                    ErrorDetail(
                        field="schema_version",
                        issue=f"Unsupported schema_version '{raw_version}'; expected '{SUPPORTED_SCHEMA_VERSION}'.",
                    ),
                ),
            )

    try:
        return ManifestSchema.model_validate(parsed_manifest)
    except ValidationError as exc:
        details = [
            ErrorDetail(
                field=_format_pydantic_loc(err.get("loc", ())),
                issue=_safe_issue_from_pydantic_error(err),
            )
            for err in exc.errors(include_url=False, include_context=True, include_input=False)
        ]
        raise RegistrationValidationError(
            code=ValidationErrorCode.MANIFEST_VALIDATION_FAILED,
            detail="Application manifest validation failed.",
            errors=details,
        ) from exc


def validate_manifest_yaml(manifest_yaml: str) -> ManifestSchema:
    """Safely parse and strictly validate hub-app.yaml without touching Compose or disk."""
    parsed = parse_safe_yaml_mapping(
        manifest_yaml,
        document_name="hub-app.yaml",
        error_code=ValidationErrorCode.MANIFEST_VALIDATION_FAILED,
    )
    return _validate_manifest_mapping(parsed)


def validate_registration_package(
    *,
    manifest_yaml: str,
    compose_yaml: str,
    project_dir: Path | str,
    projects_root: Path | str | None = None,
) -> ValidatedRegistrationPackage:
    """Run complete M1 static validation for hub-app.yaml and compose.yaml."""
    canonical_project_dir = verify_trusted_project_dir(
        project_dir,
        projects_root=projects_root,
    )
    manifest = validate_manifest_yaml(manifest_yaml)
    parsed_compose = parse_safe_yaml_mapping(
        compose_yaml,
        document_name="compose.yaml",
        error_code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
    )
    compose_summary = inspect_compose_document(
        parsed_compose,
        manifest,
        canonical_project_dir,
    )
    return ValidatedRegistrationPackage(
        manifest=manifest,
        compose_summary=compose_summary,
        canonical_project_dir=canonical_project_dir,
        manifest_yaml=manifest_yaml,
        compose_yaml=compose_yaml,
    )


def validate_registration_against_projects_root(
    *,
    manifest_yaml: str,
    compose_yaml: str,
    projects_root: Path | str,
) -> ValidatedRegistrationPackage:
    """Validate hub-app.yaml and compose.yaml deriving project_dir strictly from server projects_root.

    If ``<projects_root>/<app_id>`` exists on disk (including a dangling symlink),
    it is verified via ``verify_trusted_project_dir`` and relative bind mounts are
    checked against it. If absent, named-volume and volume-less Compose files are
    permitted while relative bind mounts are rejected.
    """
    canonical_root = verify_trusted_projects_root(projects_root)
    manifest = validate_manifest_yaml(manifest_yaml)
    candidate_dir = canonical_root / manifest.app.id

    canonical_project_dir: Path | None = None
    if os.path.lexists(candidate_dir):
        canonical_project_dir = verify_trusted_project_dir(
            candidate_dir,
            projects_root=canonical_root,
        )

    parsed_compose = parse_safe_yaml_mapping(
        compose_yaml,
        document_name="compose.yaml",
        error_code=ValidationErrorCode.COMPOSE_SECURITY_VIOLATION,
    )
    compose_summary = inspect_compose_document(
        parsed_compose,
        manifest,
        canonical_project_dir,
    )
    return ValidatedRegistrationPackage(
        manifest=manifest,
        compose_summary=compose_summary,
        canonical_project_dir=canonical_project_dir,
        manifest_yaml=manifest_yaml,
        compose_yaml=compose_yaml,
    )
