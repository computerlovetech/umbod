from dataclasses import dataclass
from uuid import UUID

from fastapi.testclient import TestClient
from httpx2 import Response

from umbod.core.administrator.connectors.deletion import DeletableKind


REVIEWS = "/api/admin/connector-deletion-reviews"


@dataclass(frozen=True)
class DeletionReviewHttp:
    client: TestClient
    kind: DeletableKind
    connector_id: str
    authentication: dict[str, str]

    @property
    def headers(self) -> dict[str, str]:
        return {
            **self.authentication, "Origin": str(self.client.base_url).rstrip("/"),
            "Sec-Fetch-Site": "same-origin", "X-Umbod-Web-Request": "1",
        }

    @property
    def connector(self) -> dict[str, str]:
        return {"connector_kind": self.kind, "connector_id": self.connector_id}

    def prepare(self) -> Response:
        return self.client.post(REVIEWS, json=self.connector, headers=self.headers)

    def pending_path(self) -> str:
        response = self.prepare()
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        pending = response.json()
        assert pending["mechanism"] == "browser_review"
        assert pending["status"] == "pending" and pending["mutation"] == "not_started"
        assert pending["receipt"] is None
        assert self.connector.items() <= pending["target"].items()
        return f"{REVIEWS}/{UUID(pending['interaction_id'])}"

    def approve(self, path: str) -> Response:
        return self.client.post(f"{path}/decision", json={"decision": "approve"}, headers=self.headers)

    def complete(self) -> None:
        path = self.pending_path()
        result = self.approve(path).raise_for_status().json()
        assert result["status"] == "completed" and result["mutation"] == "completed"
        assert result["receipt"] == {"connector": self.connector, "deleted": True}
        assert self.client.get(path, headers=self.headers).json() == result
