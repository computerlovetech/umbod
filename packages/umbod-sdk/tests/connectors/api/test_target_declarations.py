from collections.abc import Mapping
from dataclasses import replace

import pytest

from umbod_sdk.connectors import declaration
from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.manifest import MANIFEST_TARGETS, validate_manifest_schemas
from umbod_sdk.connectors.api.targets import TargetDeclarationRegistry, TargetDeclarations, TargetKindId, TargetRef


def _normalize_labels(value: object) -> dict[str, int]:
    if not isinstance(value, dict) or not all(isinstance(item, int) for item in value.values()):
        raise ValueError("Invalid labels")
    return dict(value)


def _validate_lookup(operation: object, labels: Mapping[str, int]) -> None:
    if not isinstance(operation, str) or operation not in labels:
        raise ValueError("Unknown label")


_LABELS = TargetDeclarations(
    kind=TargetKindId("label"),
    targets_field="labels",
    operations_field="lookup",
    required=False,
    normalize=_normalize_labels,
    validate_operations=_validate_lookup,
)


def test_authoring_and_host_validation_register_the_same_fields() -> None:
    authored = declaration.target_authoring().entries
    assert [(item.kind, item.targets_field, item.operations_field, item.required) for item in authored] == [
        (item.kind, item.targets_field, item.operations_field, item.required) for item in MANIFEST_TARGETS.declarations
    ]


def _lookup_name(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Invalid lookup")
    return value


def test_authoring_emits_only_registered_fields_for_distinct_kinds(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = TargetDeclarationRegistry((HTTP_DECLARATIONS, _LABELS))
    labels = declaration.http_authoring()
    labels.kind = _LABELS.kind
    labels.targets_field = _LABELS.targets_field
    labels.operations_field = _LABELS.operations_field
    labels.required = _LABELS.required
    labels.normalize = _LABELS.normalize
    labels.operations = _lookup_name
    authoring = declaration.target_authoring()
    authoring.entries = (*authoring.entries, labels)
    authoring.fields = tuple(registry.fields)
    monkeypatch.setattr(declaration, "target_authoring", lambda: authoring)
    with pytest.raises(TypeError, match="unregistered"):
        authoring.collect({"unregistered": {}})
    options = {"shared": 42}
    connector = declaration.Connector(
        id="records", name="Records", description="Records", capability_description="Read records.",
        configuration={"type": "object"}, http_targets={"shared": " Read records "}, labels=options, lookup="shared",
    )

    @connector.configuration_check
    async def check(*, configuration: object, context: object) -> None:
        pass

    @connector.tool(name="read", description="Read", input_schema={})
    async def read(*, configuration: object, context: object) -> int:
        return 42

    options.clear()
    manifest = connector.manifest()
    assert manifest["labels"] == {"shared": 42}
    assert manifest["lookup"] == "shared"
    assert manifest["http_targets"] == {"shared": "Read records"}
    assert "http_operations" not in manifest
    registry.validate(manifest)
    manifest["labels"].clear()
    assert connector.manifest()["labels"] == {"shared": 42}


def test_target_kinds_own_their_declarations_and_references() -> None:
    registry = TargetDeclarationRegistry((HTTP_DECLARATIONS, _LABELS))
    manifest = {"http_targets": {"shared": " Read records "}, "labels": {"shared": 42}, "lookup": "shared"}
    registry.validate(manifest)
    assert manifest == {"http_targets": {"shared": "Read records"}, "labels": {"shared": 42}, "lookup": "shared"}
    assert TargetRef(HTTP_DECLARATIONS.kind, "shared") != TargetRef(_LABELS.kind, "shared")
    with pytest.raises(ValueError, match="Unknown label"):
        registry.validate({"http_targets": {"api": "Read records"}, "labels": {}, "lookup": "api"})


def test_optional_kind_does_not_change_version_two_http_manifests() -> None:
    registry = TargetDeclarationRegistry((HTTP_DECLARATIONS, _LABELS))
    manifest: dict[str, object] = {"http_targets": {}}
    registry.validate(manifest)
    assert manifest == {"http_targets": {}}
    with pytest.raises(ValueError, match="Invalid labels"):
        registry.validate({"http_targets": {}, "lookup": "missing"})


@pytest.mark.parametrize("field", ["http_targets", "http_operations", "lookup"])
def test_declaration_fields_have_one_owner(field: str) -> None:
    with pytest.raises(ValueError, match="Duplicate target declaration field"):
        TargetDeclarationRegistry((HTTP_DECLARATIONS, replace(_LABELS, targets_field=field)))


def test_duplicate_declaration_kind_is_rejected() -> None:
    with pytest.raises(ValueError, match="Duplicate target declaration kind"):
        TargetDeclarationRegistry((HTTP_DECLARATIONS, replace(_LABELS, kind=HTTP_DECLARATIONS.kind)))


def test_host_validation_keeps_the_wire_shape_and_does_not_mutate_source() -> None:
    scopes = ["write", "read"]
    manifest = {
        "manifest_version": 2,
        "http_targets": {"api": {"description": " Records ", "authentication": "oauth2", "scopes": scopes}},
        "configuration_schema": {"type": "object"},
        "capability_description": "Read records.",
        "tools": [],
    }
    checked = validate_manifest_schemas(manifest)
    assert checked == {
        **manifest,
        "http_targets": {"api": {"description": "Records", "authentication": "oauth2", "scopes": ["read", "write"]}},
    }
    assert scopes == ["write", "read"]
