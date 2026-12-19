from dataclasses import replace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.target_inventory import InventoryKind, InventoryRegistry, TargetInventory
from umbod.core.connectors.portable.setup.inspection import PortableSetupSnapshot
from umbod.core.connectors.portable.setup.interfaces import TargetInterfaces
from umbod.core.connectors.portable.setup.models import HttpTargetReview
from umbod.mcp.connector_setup_contracts import PortableConfiguration
from umbod.mcp.portable_http import HttpInspection
from umbod.mcp.portable_targets import TARGETS, McpTarget, target_proposals
from umbod.proxies import Model


class _Lookup(Model):
    target_id: str
    description: str
    limit: int


class _LookupFields(Model):
    eligible_lookups: tuple[str, ...]


class _Mixed(HttpInspection, _LookupFields):
    pass


_LOOKUP: InventoryKind[_Lookup] = InventoryKind(
    TargetKindId("lookup"), _Lookup, lambda snapshot: _LOOKUP.group((), ""),
    lambda manifest, group: not group.declarations, lambda manifest, candidate: True,
)
_HTTP, = TARGETS.entries
_INVENTORY = InventoryRegistry((HTTP_INVENTORY, _LOOKUP))
_ADAPTER = McpTarget(
    key=_LOOKUP, field="lookups", review=_Lookup, label="lookup", proposals=lambda configuration: (),
    inspect=lambda snapshot: _LookupFields(eligible_lookups=snapshot.for_kind(_LOOKUP).eligible_target_ids),
    compare=lambda report: Model(), submission=lambda result, output: "", configurable=lambda result: False,
    prepare="", guidance="", submission_fields=(),
)


def test_registered_inspection_and_review_keep_identical_ids_separate() -> None:
    registry = TargetInterfaces(_INVENTORY, (_HTTP, _ADAPTER))
    lookup = _Lookup(target_id="shared", description="Lookup", limit=3)
    declaration = ManagedHttpTargetDeclaration(target_id="shared", description="HTTP")
    http = HttpTargetReview(
        target_id="shared", description="HTTP", origin="https://api.example", authentication_type="none", action="replace",
    )
    inventory = TargetInventory((_LOOKUP.group((lookup,), ""), HTTP_INVENTORY.group((declaration,), "")))
    snapshot = PortableSetupSnapshot(
        uuid4(), False, True, (), inventory, frozenset({TargetRef(HTTP_INVENTORY.kind, "shared")}),
    )
    result = registry.project(_Mixed, lambda entry: entry.inspect(snapshot))
    assert result.eligible_lookups == ("shared",)
    assert result.eligible_target_ids == ()
    assert result.replaceable_target_ids == ("shared",)
    assert registry.reviews((lookup, http)) == {"lookups": (lookup,), "http_targets": (http,)}
    assert registry.reviews(()) == {"lookups": (), "http_targets": ()}
    with pytest.raises(ValueError, match="Unsupported target review"):
        TARGETS.reviews((lookup,))
    with pytest.raises(ValueError, match="Invalid target projection"):
        registry.project(HttpInspection, lambda entry: entry.inspect(snapshot))
    with pytest.raises(ValueError, match="Incomplete target projection"):
        TARGETS.project(_Mixed, lambda entry: entry.inspect(snapshot))


def test_registration_rejects_missing_duplicate_and_forged_target_ownership() -> None:
    with pytest.raises(ValueError, match="Incomplete target interface"):
        TargetInterfaces(_INVENTORY, (_HTTP,))
    with pytest.raises(ValueError, match="Incomplete target interface"):
        TargetInterfaces(_INVENTORY, (_HTTP, _ADAPTER, _ADAPTER))
    with pytest.raises(ValueError, match="Incomplete target interface"):
        TargetInterfaces(_INVENTORY, (_HTTP, replace(_ADAPTER, key=replace(_LOOKUP))))
    with pytest.raises(ValueError, match="Ambiguous target interface"):
        TargetInterfaces(_INVENTORY, (_HTTP, replace(_ADAPTER, field=_HTTP.field)))
    with pytest.raises(ValueError, match="Ambiguous target interface"):
        TargetInterfaces(_INVENTORY, (_HTTP, replace(_ADAPTER, review=_HTTP.review)))


def test_mcp_configuration_remains_closed_to_credentials_and_unregistered_fields() -> None:
    assert target_proposals(PortableConfiguration.model_validate({"settings": {"team": "blue"}})) == ()
    target = {"target_id": "shared", "origin": "https://api.example", "authentication_type": "bearer"}
    payloads: tuple[dict[str, object], ...] = ({"lookups": []}, {"http_targets": [{**target, "bearer_token": "private-value"}]})
    for payload in payloads:
        with pytest.raises(ValidationError) as error:
            PortableConfiguration.model_validate(payload)
        assert "private-value" not in str(error.value)
