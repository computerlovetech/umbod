from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import cast

import pytest
from umbod_sdk.connectors.api import manifest as sdk_manifest
from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.targets import TargetDeclarationRegistry, TargetKindId

from umbod.core.connectors.portable import PortableExecutionError
from umbod.core.connectors.portable.targets import TargetKind, TargetRegistration, TargetRegistry, http_target
from umbod.core.connectors.portable.validation import read_manifest


@dataclass(frozen=True)
class _Lookup:
    values: tuple[str, ...]


_LOOKUP: TargetKind[_Lookup, Callable[[int], str]] = TargetKind(TargetKindId("lookup"), _Lookup)


class _LookupStrategy:
    @asynccontextmanager
    async def open(self, invocation: _Lookup) -> AsyncIterator[Callable[[int], str]]:
        yield invocation.values.__getitem__


_REGISTRATION = TargetRegistration(_LOOKUP, _LookupStrategy())


@pytest.mark.asyncio
async def test_registered_target_uses_its_own_dispatch_contract_and_invocation_state() -> None:
    registry = TargetRegistry(http_target(5), _REGISTRATION)
    async with registry.open(_LOOKUP, _Lookup(("first",))) as first:
        async with registry.open(_LOOKUP, _Lookup(("second",))) as second:
            assert first(0) == "first"
            assert second(0) == "second"


def test_negative_http_budget_is_rejected_at_registration() -> None:
    with pytest.raises(ValueError, match="Invalid portable HTTP call limit"):
        http_target(max_calls=-1)


def test_duplicate_target_names_are_rejected_even_for_distinct_keys() -> None:
    duplicate: TargetKind[_Lookup, Callable[[int], str]] = TargetKind(TargetKindId("lookup"), _Lookup)
    with pytest.raises(ValueError, match="Duplicate portable target kind"):
        TargetRegistry(_REGISTRATION, TargetRegistration(duplicate, _LookupStrategy()))


def test_unknown_target_does_not_fall_back_to_http() -> None:
    with pytest.raises(PortableExecutionError):
        TargetRegistry(http_target(5)).open(_LOOKUP, _Lookup(()))


def test_matching_name_does_not_authorize_an_unregistered_key() -> None:
    other: TargetKind[_Lookup, Callable[[int], str]] = TargetKind(TargetKindId("lookup"), _Lookup)
    with pytest.raises(PortableExecutionError):
        TargetRegistry(_REGISTRATION).open(other, _Lookup(()))


@pytest.mark.parametrize("field", ["labels", "lookup"])
def test_backend_rejects_registered_fields_that_the_pinned_manifest_cannot_represent(
    monkeypatch: pytest.MonkeyPatch, field: str,
) -> None:
    extension = replace(
        HTTP_DECLARATIONS, kind=TargetKindId("extra"), targets_field="labels",
        operations_field="lookup", required=False,
    )
    registry = TargetDeclarationRegistry((HTTP_DECLARATIONS, extension))
    monkeypatch.setattr(sdk_manifest, "MANIFEST_TARGETS", registry)
    manifest = {
        "manifest_version": 2, "connector_id": "example", "display_name": "Example",
        "description": "Sample", "capability_description": "Read records.",
        "configuration_schema": {"type": "object"}, "configuration_check_handler_id": "configuration_check",
        "tools": [], "http_targets": {},
    }
    assert read_manifest(manifest) == manifest
    for unsupported in ("lookup_targets", "lookup_operations"):
        with pytest.raises(PortableExecutionError, match="Invalid portable connector manifest"):
            read_manifest({**manifest, unsupported: {}})
    with pytest.raises(PortableExecutionError, match="Invalid portable connector manifest"):
        read_manifest({**manifest, field: {"api": "Read records"}})


def test_wrong_invocation_type_is_rejected_before_opening_strategy() -> None:
    with pytest.raises(PortableExecutionError):
        TargetRegistry(_REGISTRATION).open(_LOOKUP, cast(_Lookup, object()))
