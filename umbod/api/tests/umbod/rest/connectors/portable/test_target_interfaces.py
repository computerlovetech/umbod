from dataclasses import replace

import pytest
from umbod_sdk.connectors.api.targets import TargetKindId

from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.managed.target_inventory import InventoryRegistry
from umbod.core.connectors.portable.setup.interfaces import TargetInterfaces
from umbod.proxies import Model
from umbod.rest.connectors.portable.target_interfaces import TARGETS, TargetError, target_error


class _Conflict(Exception):
    pass


class _LookupReview(Model):
    target_id: str
    limit: int


def test_registered_errors_are_scoped_to_the_selected_host() -> None:
    http, = TARGETS.entries
    key = replace(HTTP_INVENTORY, kind=TargetKindId("lookup"))
    lookup = replace(
        http, key=key, field="lookups", review=_LookupReview,
        error=TargetError(_Conflict, lambda error: (409, "lookup_changed")),
    )
    registry = TargetInterfaces(InventoryRegistry((HTTP_INVENTORY, key)), (http, lookup))
    conflict = _Conflict("private details")
    assert target_error(registry, conflict) == (409, "lookup_changed")
    with pytest.raises(ValueError, match="Unsupported target error"):
        target_error(TARGETS, conflict)
    assert TARGETS.entries == (http,)
