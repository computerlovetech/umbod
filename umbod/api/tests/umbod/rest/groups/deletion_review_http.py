from dataclasses import dataclass, field
from uuid import UUID

from fastapi.testclient import TestClient
from httpx2 import Response

from umbod.config.defaults import PUBLIC_SITE_ORIGIN


REVIEWS = "/api/admin/action-reviews"


@dataclass(frozen=True)
class GroupDeletionHttp:
    client: TestClient
    group_id: str
    authentication: dict[str, str] = field(default_factory=dict)

    @property
    def headers(self) -> dict[str, str]:
        return {**self.authentication, "Origin": PUBLIC_SITE_ORIGIN, "X-Umbod-Web-Request": "1"}

    def prepare(self, revision: int = 1) -> Response:
        return self.client.post(REVIEWS, headers=self.headers, json={
            "operation": "delete_group", "group_id": self.group_id, "expected_revision": revision,
        })

    def approve(self, prepared: Response) -> None:
        review = prepared.raise_for_status().json()
        assert review["target"]["group_id"] == self.group_id
        path = f"{REVIEWS}/{UUID(review['interaction_id'])}/decision"
        response = self.client.post(path, headers=self.headers, json={"decision": "approve"})
        assert response.raise_for_status().json()["receipt"] == {"group_id": self.group_id, "deleted": True}

    def complete(self) -> None:
        self.approve(self.prepare())
