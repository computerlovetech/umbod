from collections.abc import Mapping
from types import MappingProxyType

import httpx2
from httpx2 import Client, Response

_GROUPS = "/api/admin/groups"
_GRANTS = "/api/admin/permissions/group-grants"
_NO_HEADERS: Mapping[str, str] = MappingProxyType({})


def register_group(
    client: Client, group_id: str, *, headers: Mapping[str, str] = _NO_HEADERS
) -> None:
    response = client.post(_GROUPS, json={"group_id": group_id}, headers=headers)
    assert response.status_code == 204, response.text


def _group_instance_headers(
    response: Response | httpx2.Response, headers: Mapping[str, str]
) -> dict[str, str]:
    assert response.status_code == 200, response.text
    assert "Group-Instance" in response.headers, "Expected a registered group"
    return {**headers, "Group-Instance": response.headers["Group-Instance"]}


def request_connector_grant_patch(
    client: Client,
    group_id: str,
    changes: Mapping[str, object],
    *,
    headers: Mapping[str, str] = _NO_HEADERS,
) -> Response:
    params = {"group_id": group_id}
    current = client.get(_GRANTS, params=params, headers=headers)
    return client.patch(
        _GRANTS, params=params, headers=_group_instance_headers(current, headers),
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


async def patch_connector_grants_async(
    client: httpx2.AsyncClient, group_id: str, changes: Mapping[str, object]
) -> None:
    params = {"group_id": group_id}
    current = await client.get(_GRANTS, params=params)
    response = await client.patch(
        _GRANTS, params=params, headers=_group_instance_headers(current, _NO_HEADERS),
        json={**changes, "operation": "patch_connectors"},
    )
    assert response.status_code == 204, response.text
