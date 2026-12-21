"""Unit tests for the safe YAML parser (duplicate keys, custom tags, limits)."""

from __future__ import annotations

import pytest

from hub.validation.exceptions import RegistrationValidationError, ValidationErrorCode
from hub.validation.yaml_parser import parse_safe_yaml_mapping


def test_parse_valid_yaml_mapping() -> None:
    parsed = parse_safe_yaml_mapping(
        "schema_version: '1.0'\napp:\n  id: fieldsense\n",
        document_name="hub-app.yaml",
    )
    assert parsed == {"schema_version": "1.0", "app": {"id": "fieldsense"}}


@pytest.mark.parametrize(
    "raw_yaml",
    [
        "",
        "   \n\t\n",
        "# comment only\n",
    ],
)
def test_reject_empty_yaml_document(raw_yaml: str) -> None:
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping(raw_yaml, document_name="hub-app.yaml")
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED


def test_reject_malformed_yaml() -> None:
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping("app:\n  id: [unclosed\n", document_name="hub-app.yaml")
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED
    assert "Malformed YAML syntax" in exc_info.value.errors[0].issue


def test_reject_duplicate_top_level_key() -> None:
    raw = "schema_version: '1.0'\napp:\n  id: one\napp:\n  id: two\n"
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping(raw, document_name="hub-app.yaml")
    assert exc_info.value.errors[0].field == "app"
    assert "Duplicate YAML key" in exc_info.value.errors[0].issue


def test_reject_duplicate_nested_key() -> None:
    raw = "app:\n  id: fieldsense\n  source:\n    type: git\n    type: oci\n"
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping(raw, document_name="hub-app.yaml")
    assert exc_info.value.errors[0].field == "app.source.type"


def test_reject_duplicate_key_inside_list_item_mapping() -> None:
    raw = (
        "runtime:\n"
        "  ports:\n"
        "    - name: mqtt\n"
        "      service: broker\n"
        "      name: mqtt2\n"
    )
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping(raw, document_name="hub-app.yaml")
    assert exc_info.value.errors[0].field == "runtime.ports[0].name"


def test_reject_colliding_bool_and_int_keys() -> None:
    raw = "map:\n  true: yes\n  1: also_yes\n"
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping(raw, document_name="hub-app.yaml")
    assert "Duplicate YAML key" in exc_info.value.errors[0].issue


@pytest.mark.parametrize(
    "raw_yaml",
    [
        "app: !custom value\n",
        "app: !!python/object/apply:os.system ['echo hi']\n",
        "base: &b\n  a: 1\nchild:\n  <<: *b\n",
        "items: !!set\n  ? a\n",
    ],
)
def test_reject_custom_yaml_tags_and_merge_keys(raw_yaml: str) -> None:
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping(raw_yaml, document_name="hub-app.yaml")
    assert exc_info.value.code == ValidationErrorCode.MANIFEST_VALIDATION_FAILED


@pytest.mark.parametrize("raw_yaml", ["- item1\n- item2\n", '"just a string"\n', "42\n"])
def test_reject_non_mapping_root(raw_yaml: str) -> None:
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping(raw_yaml, document_name="hub-app.yaml")
    assert "mapping" in exc_info.value.detail


def test_reject_multiple_yaml_documents() -> None:
    with pytest.raises(RegistrationValidationError) as exc_info:
        parse_safe_yaml_mapping("a: 1\n---\nb: 2\n", document_name="hub-app.yaml")
    assert "Multiple YAML documents" in exc_info.value.errors[0].issue


def test_reject_nul_bytes_and_non_string_input() -> None:
    with pytest.raises(RegistrationValidationError):
        parse_safe_yaml_mapping("a: 1\x00\n", document_name="hub-app.yaml")
    with pytest.raises(RegistrationValidationError):
        parse_safe_yaml_mapping(None, document_name="hub-app.yaml")  # type: ignore[arg-type]


def test_reject_oversized_input_and_excessive_nesting_and_alias_bomb() -> None:
    with pytest.raises(RegistrationValidationError) as size_exc:
        parse_safe_yaml_mapping("a: " + ("x" * 200), document_name="hub-app.yaml", max_bytes=64)
    assert "maximum size" in size_exc.value.errors[0].issue

    deep_yaml = "\n".join(f"{'  ' * i}k{i}:" for i in range(12)) + " 1\n"
    with pytest.raises(RegistrationValidationError) as depth_exc:
        parse_safe_yaml_mapping(deep_yaml, document_name="hub-app.yaml", max_depth=5)
    assert "nesting depth" in depth_exc.value.errors[0].issue

    bomb_yaml = (
        "a: &a ['x', 'x', 'x', 'x', 'x']\n"
        "b: &b [*a, *a, *a, *a, *a]\n"
        "c: &c [*b, *b, *b, *b, *b]\n"
        "d: [*c, *c, *c, *c, *c]\n"
    )
    with pytest.raises(RegistrationValidationError) as bomb_exc:
        parse_safe_yaml_mapping(bomb_yaml, document_name="hub-app.yaml", max_nodes=100)
    assert "structural complexity" in bomb_exc.value.errors[0].issue
