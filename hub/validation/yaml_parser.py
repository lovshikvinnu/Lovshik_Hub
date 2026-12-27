"""Safe YAML parser rejecting duplicate keys, custom tags, and resource bombs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import yaml
from yaml.constructor import ConstructorError

from hub.schemas.common import ErrorDetail
from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode

DEFAULT_MAX_YAML_BYTES = 256 * 1024  # 256 KiB
DEFAULT_MAX_YAML_DEPTH = 32
DEFAULT_MAX_YAML_NODES = 10_000

_ALLOWED_CORE_TAGS = frozenset(
    {
        "tag:yaml.org,2002:map",
        "tag:yaml.org,2002:seq",
        "tag:yaml.org,2002:str",
        "tag:yaml.org,2002:int",
        "tag:yaml.org,2002:float",
        "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:null",
    }
)


class _StrictSafeLoader(yaml.SafeLoader):
    """Restricted PyYAML SafeLoader subclass."""


@dataclass
class _ParseBudget:
    max_depth: int
    max_nodes: int
    node_count: int = 0

    def consume_node(self, field_path: str, code: ValidationErrorCode) -> None:
        self.node_count += 1
        if self.node_count > self.max_nodes:
            raise RegistrationValidationError(
                code=code,
                detail="YAML input exceeds structural node limits.",
                errors=(
                    ErrorDetail(
                        field=field_path,
                        issue="YAML document exceeds maximum allowed structural complexity.",
                    ),
                ),
            )


def _format_path(base: str, segment: str) -> str:
    if not base:
        return segment
    if segment.startswith("["):
        return f"{base}{segment}"
    return f"{base}.{segment}"


def _construct_checked_node(
    loader: _StrictSafeLoader,
    node: yaml.Node,
    *,
    path: str,
    depth: int,
    budget: _ParseBudget,
    error_code: ValidationErrorCode,
    root_label: str,
) -> Any:
    if depth > budget.max_depth:
        raise RegistrationValidationError(
            code=error_code,
            detail="YAML input exceeds maximum nesting depth.",
            errors=(
                ErrorDetail(
                    field=path or root_label,
                    issue=f"YAML nesting depth exceeds limit of {budget.max_depth}.",
                ),
            ),
        )

    budget.consume_node(path or root_label, error_code)

    if node.tag not in _ALLOWED_CORE_TAGS:
        raise RegistrationValidationError(
            code=error_code,
            detail="Unsupported or custom YAML tag detected.",
            errors=(
                ErrorDetail(
                    field=path or root_label,
                    issue="Custom or non-standard YAML tags are not allowed.",
                ),
            ),
        )

    if isinstance(node, yaml.ScalarNode):
        try:
            return loader.construct_object(node, deep=False)
        except ConstructorError as exc:
            raise RegistrationValidationError(
                code=error_code,
                detail="Unsupported YAML scalar value.",
                errors=(
                    ErrorDetail(
                        field=path or root_label,
                        issue="YAML scalar cannot be safely constructed.",
                    ),
                ),
            ) from exc

    if isinstance(node, yaml.SequenceNode):
        items: list[Any] = []
        for idx, item_node in enumerate(node.value):
            child_path = _format_path(path, f"[{idx}]")
            items.append(
                _construct_checked_node(
                    loader,
                    item_node,
                    path=child_path,
                    depth=depth + 1,
                    budget=budget,
                    error_code=error_code,
                    root_label=root_label,
                )
            )
        return items

    if isinstance(node, yaml.MappingNode):
        mapping: dict[Any, Any] = {}
        seen_typed_keys: set[tuple[type[Any], Any]] = set()
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise RegistrationValidationError(
                    code=error_code,
                    detail="YAML merge keys are not permitted.",
                    errors=(
                        ErrorDetail(
                            field=path or root_label,
                            issue="YAML merge key '<<' is not allowed.",
                        ),
                    ),
                )
            key_val = _construct_checked_node(
                loader,
                key_node,
                path=path or root_label,
                depth=depth + 1,
                budget=budget,
                error_code=error_code,
                root_label=root_label,
            )
            if not isinstance(key_val, (str, int, float, bool)) or key_val is None:
                raise RegistrationValidationError(
                    code=error_code,
                    detail="YAML mapping keys must be scalar values.",
                    errors=(
                        ErrorDetail(
                            field=path or root_label,
                            issue="Mapping keys must be scalar strings or numbers.",
                        ),
                    ),
                )
            key_marker = (type(key_val), key_val)
            child_path = _format_path(path, str(key_val))
            # Check both exact (type, value) and Python dict-key equivalence (e.g., True vs 1).
            if key_marker in seen_typed_keys or key_val in mapping:
                raise RegistrationValidationError(
                    code=error_code,
                    detail="Duplicate YAML keys are not permitted.",
                    errors=(
                        ErrorDetail(
                            field=child_path,
                            issue=f"Duplicate YAML key '{key_val}'.",
                        ),
                    ),
                )
            seen_typed_keys.add(key_marker)
            mapping[key_val] = _construct_checked_node(
                loader,
                value_node,
                path=child_path,
                depth=depth + 1,
                budget=budget,
                error_code=error_code,
                root_label=root_label,
            )
        return mapping

    raise RegistrationValidationError(
        code=error_code,
        detail="Unsupported YAML node structure.",
        errors=(
            ErrorDetail(
                field=path or root_label,
                issue="Unsupported YAML node type.",
            ),
        ),
    )


def parse_safe_yaml_mapping(
    raw_yaml: str,
    *,
    document_name: str,
    error_code: ValidationErrorCode = ValidationErrorCode.MANIFEST_VALIDATION_FAILED,
    max_bytes: int = DEFAULT_MAX_YAML_BYTES,
    max_depth: int = DEFAULT_MAX_YAML_DEPTH,
    max_nodes: int = DEFAULT_MAX_YAML_NODES,
) -> dict[Any, Any]:
    """Parse raw YAML into a Python dict while rejecting duplicates, custom tags, and bombs."""
    if not isinstance(raw_yaml, str):
        raise RegistrationValidationError(
            code=error_code,
            detail=f"{document_name} must be a YAML string.",
            errors=(ErrorDetail(field=document_name, issue="YAML input must be a string."),),
        )

    if "\x00" in raw_yaml:
        raise RegistrationValidationError(
            code=error_code,
            detail=f"{document_name} contains invalid NUL bytes.",
            errors=(ErrorDetail(field=document_name, issue="NUL bytes are not allowed in YAML."),),
        )

    encoded_size = len(raw_yaml.encode("utf-8"))
    if encoded_size > max_bytes:
        raise RegistrationValidationError(
            code=error_code,
            detail=f"{document_name} exceeds maximum allowed size.",
            errors=(
                ErrorDetail(
                    field=document_name,
                    issue=f"YAML input exceeds maximum size of {max_bytes} bytes.",
                ),
            ),
        )

    if not raw_yaml.strip():
        raise RegistrationValidationError(
            code=error_code,
            detail=f"{document_name} must not be empty.",
            errors=(ErrorDetail(field=document_name, issue="YAML document must not be empty."),),
        )

    loader = _StrictSafeLoader(raw_yaml)
    try:
        try:
            root_node = loader.get_single_node()
        except yaml.composer.ComposerError as exc:
            raise RegistrationValidationError(
                code=error_code,
                detail=f"{document_name} contains multiple YAML documents.",
                errors=(
                    ErrorDetail(
                        field=document_name,
                        issue="Multiple YAML documents are not supported.",
                    ),
                ),
            ) from exc
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            location = (
                f" at line {mark.line + 1}, column {mark.column + 1}"
                if mark is not None
                else ""
            )
            raise RegistrationValidationError(
                code=error_code,
                detail=f"{document_name} is not valid YAML.",
                errors=(
                    ErrorDetail(
                        field=document_name,
                        issue=f"Malformed YAML syntax{location}.",
                    ),
                ),
            ) from exc

        if root_node is None:
            raise RegistrationValidationError(
                code=error_code,
                detail=f"{document_name} must not be empty.",
                errors=(
                    ErrorDetail(field=document_name, issue="YAML document must not be empty."),
                ),
            )

        if not isinstance(root_node, yaml.MappingNode):
            raise RegistrationValidationError(
                code=error_code,
                detail=f"{document_name} root must be a YAML mapping.",
                errors=(
                    ErrorDetail(
                        field=document_name,
                        issue="YAML document root must be a key-value mapping.",
                    ),
                ),
            )

        budget = _ParseBudget(max_depth=max_depth, max_nodes=max_nodes)
        parsed = _construct_checked_node(
            loader,
            root_node,
            path="",
            depth=1,
            budget=budget,
            error_code=error_code,
            root_label=document_name,
        )
        if not isinstance(parsed, dict):
            raise RegistrationValidationError(
                code=error_code,
                detail=f"{document_name} root must be a YAML mapping.",
                errors=(
                    ErrorDetail(
                        field=document_name,
                        issue="YAML document root must be a key-value mapping.",
                    ),
                ),
            )
        return parsed
    finally:
        loader.dispose()
