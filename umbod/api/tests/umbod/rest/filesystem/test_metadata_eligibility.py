from collections.abc import Sequence
from typing import Literal

import pytest

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.access import CallerNodeSummary
from umbod.core.filesystem.browsing import NodeSummary
from umbod.core.filesystem.errors import StorageFailure
from umbod.rest.filesystem.deps import get_filesystem_access

from .http_support import FilesystemHttp, SeededFilesystemHttp
from .test_content import upload_file
from .test_http_contract import BASE


@pytest.mark.parametrize("access,methods", [
    ("read", {"GET", "OPTIONS"}),
    ("read_write", {"GET", "OPTIONS", "PATCH", "DELETE"}),
])
def test_options_reports_shared_namespace_access(
    filesystem_http: FilesystemHttp, access: Literal["read", "read_write"], methods: set[str],
) -> None:
    from .http_support import create_shared_namespace, replace_shared_access

    namespace = create_shared_namespace(filesystem_http, "read_write")
    client = filesystem_http.client
    node = upload_file(client, f"{BASE}/nodes/{namespace.root_node_id}/uploads", "shared", b"bytes").json()
    replace_shared_access(filesystem_http, namespace, access)
    response = client.options(f"{BASE}/nodes/{node['id']}", headers={"Authorization": "Bearer bob"})
    assert response.status_code == 204
    assert set(response.headers["allow"].split(", ")) == methods
    assert response.headers["cache-control"] == "no-store"
    current = client.get(f"{BASE}/nodes/{node['id']}").json()
    assert current["visible_to"] == {
        "type": "namespace", "namespace_id": str(namespace.id), "kind": "shared", "name": namespace.name,
    }


class FailingAccessProjection:
    async def enrich_nodes(self, caller: CallerSnapshot, nodes: Sequence[NodeSummary]) -> list[CallerNodeSummary]:
        raise StorageFailure()


def test_options_does_not_mask_storage_failure(filesystem_http: SeededFilesystemHttp) -> None:
    filesystem_http.app.dependency_overrides[get_filesystem_access] = FailingAccessProjection
    response = filesystem_http.client.options(f"{BASE}/nodes/{filesystem_http.home_id}")
    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "filesystem_storage_failure"
