import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from umbod.hosting.local_browser import LocalBrowserOriginMiddleware

_SITE_ORIGIN = "http://127.0.0.1:8000"


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.add_middleware(LocalBrowserOriginMiddleware, site_origin=_SITE_ORIGIN)

    @app.api_route("/api/settings", methods=["GET", "POST"])
    def settings() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app)


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://unrelated.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "same-site"}],
)
def test_unsafe_local_request_rejects_cross_origin_browser(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post("/api/settings", headers=headers).status_code == 403


@pytest.mark.parametrize("headers", [{"Origin": _SITE_ORIGIN}, {}])
def test_unsafe_local_request_allows_same_origin_browser_and_cli(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post("/api/settings", headers=headers).status_code == 200


def test_local_browser_origin_check_preserves_get_navigation(client: TestClient) -> None:
    assert client.get("/api/settings", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200
