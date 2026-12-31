from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

import httpx2

from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN
from live_runtime_tests.support.mcp import checked


@dataclass(frozen=True)
class GroupTarget:
    group_id: str
    instance_id: str

    @classmethod
    def select(cls, catalogue: httpx2.Response, group_id: str) -> GroupTarget:
        assert catalogue.status_code == 200
        row, = (item for item in catalogue.json()["groups"] if item["group_id"] == group_id)
        assert re.fullmatch("[0-9a-f]{32}", row["instance_id"])
        return cls(group_id, row["instance_id"])

    @property
    def membership(self) -> dict[str, str]:
        return {"group_id": self.group_id, "instance_id": self.instance_id}

    @property
    def identity(self) -> dict[str, object]:
        return {"group_id": self.group_id, "target": {"kind": "group", "target_id": self.instance_id}}

    def path(self, domain: str) -> str:
        return f"/api/admin/permissions/targets/group/{self.instance_id}/{domain}"

    def connectors(self, api: httpx2.Client) -> dict[str, Any]:
        response = api.get(self.path("connector-grants"))
        assert response.status_code == 200
        snapshot = response.json()
        assert self.identity.items() <= snapshot.items()
        return snapshot

    def set_namespace_access(
        self, api: httpx2.Client, namespace: dict[str, Any], access: Literal["read", "read_write", "none"],
    ) -> dict[str, Any]:
        response = api.patch(self.path("filesystem-grants"), json={
            "operation": "set_namespace_access",
            "resource": {"kind": "filesystem_namespace", "namespace_id": namespace["id"]},
            "expected_revision": namespace["revision"], "access": access,
        })
        assert response.status_code == 204 and not response.content
        assert response.headers["cache-control"] == "no-store"
        namespaces = checked(api.get(NAMESPACE_ADMIN))["namespaces"]
        saved, = (item for item in namespaces if item["id"] == namespace["id"])
        assert saved["revision"] == namespace["revision"] + 1
        for field in ("root_node_id", "name", "description", "root_revision"):
            assert saved[field] == namespace[field]
        expected = {group["group_id"]: group["access"] for group in namespace["groups"]}
        if access == "none":
            expected.pop(self.group_id)
        else:
            expected[self.group_id] = access
        assert {group["group_id"]: group["access"] for group in saved["groups"]} == expected
        return saved

    def request_connectors(self, api: httpx2.Client, changes: dict[str, object]) -> httpx2.Response:
        return api.patch(self.path("connector-grants"), json={"operation": "patch_connectors", **changes})

    def patch_connectors(self, api: httpx2.Client, changes: dict[str, object]) -> None:
        response = self.request_connectors(api, changes)
        assert response.status_code == 204 and not response.content, response.status_code


def group_target(api: httpx2.Client, group_id: str) -> GroupTarget:
    return GroupTarget.select(api.get("/api/admin/groups"), group_id)
