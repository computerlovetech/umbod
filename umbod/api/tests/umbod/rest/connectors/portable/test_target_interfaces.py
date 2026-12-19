from dataclasses import replace

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from umbod_sdk.connectors.api.targets import TargetKindId

from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable.managed.target_inventory import InventoryRegistry
from umbod.core.connectors.portable.setup.interfaces import TargetInterfaces
from umbod.proxies import Model
from umbod.rest.connectors.portable.routes import target_router
from umbod.rest.connectors.portable.target_interfaces import TARGETS, TargetError


class _Conflict(Exception):
    pass


class _LookupReview(Model):
    target_id: str
    limit: int


async def _lookup(target_id: str) -> _LookupReview:
    if target_id == "stale":
        raise _Conflict("private details")
    return _LookupReview(target_id=target_id, limit=5)


def _register(router: APIRouter) -> None:
    router.add_api_route("/lookups/{target_id}", _lookup, methods=["GET"])


def test_registered_router_extends_only_the_selected_host() -> None:
    http, = TARGETS.entries
    key = replace(HTTP_INVENTORY, kind=TargetKindId("lookup"))
    lookup = replace(
        http, key=key, field="lookups", review=_LookupReview, register=_register,
        error=TargetError(_Conflict, lambda error: (409, "lookup_changed")),
    )
    registry = TargetInterfaces(InventoryRegistry((HTTP_INVENTORY, key)), (http, lookup))
    app = FastAPI()
    app.include_router(target_router(registry), prefix="/portable")
    paths = app.openapi()["paths"]
    assert set(paths["/portable/{connector_id}/http-authentication"]) == {"get"}
    assert set(paths["/portable/{connector_id}/http-authentication/{target_id}"]) == {"put", "delete"}
    assert set(paths["/portable/lookups/{target_id}"]) == {"get"}
    with TestClient(app) as client:
        assert client.get("/portable/lookups/shared").json() == {"target_id": "shared", "limit": 5}
        conflict = client.get("/portable/lookups/stale")
        assert conflict.status_code == 409
        assert conflict.json() == {"detail": {"code": "lookup_changed"}}
    assert TARGETS.entries == (http,)
