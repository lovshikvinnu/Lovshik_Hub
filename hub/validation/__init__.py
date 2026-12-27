"""Pure static manifest and Compose security validation for M1."""

from hub.validation.compose import ComposeInspectionSummary, inspect_compose_document
from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode
from hub.validation.paths import (
    validate_bind_mount_source,
    validate_compose_file_reference,
    verify_trusted_project_dir,
    verify_trusted_projects_root,
)
from hub.validation.schemas import (
    RESERVED_APP_IDS,
    SUPPORTED_SCHEMA_VERSION,
    AppSchema,
    BackupSchema,
    BackupStrategy,
    EnvSchema,
    GitSourceSchema,
    HealthcheckSchema,
    ManifestSchema,
    OciSourceSchema,
    PreBackupHookSchema,
    RequiredSecretSchema,
    ResourcesSchema,
    RoutingSchema,
    RuntimePortSchema,
    RuntimeSchema,
    StorageVolumeSchema,
)
from hub.validation.service import (
    ValidatedRegistrationPackage,
    validate_manifest_yaml,
    validate_registration_against_projects_root,
    validate_registration_package,
)
from hub.validation.yaml_parser import parse_safe_yaml_mapping

__all__ = [
    "AppSchema",
    "BackupSchema",
    "BackupStrategy",
    "ComposeInspectionSummary",
    "EnvSchema",
    "GitSourceSchema",
    "HealthcheckSchema",
    "ManifestSchema",
    "OciSourceSchema",
    "PreBackupHookSchema",
    "RESERVED_APP_IDS",
    "RegistrationValidationError",
    "RequiredSecretSchema",
    "ResourcesSchema",
    "RoutingSchema",
    "RuntimePortSchema",
    "RuntimeSchema",
    "SUPPORTED_SCHEMA_VERSION",
    "StorageVolumeSchema",
    "ValidatedRegistrationPackage",
    "ValidationErrorCode",
    "inspect_compose_document",
    "parse_safe_yaml_mapping",
    "validate_bind_mount_source",
    "validate_compose_file_reference",
    "validate_manifest_yaml",
    "validate_registration_against_projects_root",
    "validate_registration_package",
    "verify_trusted_project_dir",
    "verify_trusted_projects_root",
]
