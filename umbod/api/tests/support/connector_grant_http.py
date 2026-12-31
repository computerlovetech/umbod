from collections.abc import Mapping
from types import MappingProxyType

from httpx2 import Client, Response

_GROUPS = "/api/admin/groups"
_NO_HEADERS: Mapping[str, str] = MappingProxyType({})


def register_group(
    client: Client, group_id: str, *, headers: Mapping[str, str] = _NO_HEADERS
) -> None:
    response = client.post(_GROUPS, json={"group_id": group_id}, headers=headers)
    assert response.status_code == 204, response.text


def group_instance_id(
    client: Client, group_id: str, *, headers: Mapping[str, str] = _NO_HEADERS
) -> str:
    catalogue = client.get(_GROUPS, headers=headers).raise_for_status().json()
    instance, = (row["instance_id"] for row in catalogue["groups"] if row["group_id"] == group_id)
    return instance


def connector_grants_path(instance_id: str) -> str:
    return f"/api/admin/permissions/targets/group/{instance_id}/connector-grants"


def request_connector_grant_patch(
    client: Client,
    group_id: str,
    changes: Mapping[str, object],
    *,
    headers: Mapping[str, str] = _NO_HEADERS,
) -> Response:
    instance = group_instance_id(client, group_id, headers=headers)
    return client.patch(
        connector_grants_path(instance), headers=headers,
        json={**changes, "operation": "patch_connectors"},
    )


def patch_connector_grants(
    client: Client,
    group_id: str,
    changes: Mapping[str, object],
    *,
    headers: Mapping[str, str] = _NO_HEADERS,
) -> None:
    response = request_connector_grant_patch(client, group_id, changes, headers=headers)
    assert response.status_code == 204, response.text
