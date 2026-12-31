import os
from uuid import uuid4

import httpx2
import pytest

from live_runtime_tests.support.deletion import delete_group
from live_runtime_tests.support.endpoints import RuntimeEndpoints

pytestmark = pytest.mark.live_unmapped_identity

_GROUPS = "/api/admin/groups"


def test_group_pages_cross_workers_and_expire_on_visible_changes(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    secondary = os.environ["UMBOD_TEST_API_B_BASE_URL"] + _GROUPS
    member = {"Authorization": f"Bearer {os.environ['UMBOD_TEST_MEMBER_BEARER_TOKEN']}"}
    admin = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    created: list[str] = []
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=admin, timeout=10) as api:
        assert api.get(_GROUPS, params={"page_size": 0}, headers=member).status_code == 403
        try:
            for _ in range(2):
                group_id = f"page-{uuid4().hex}"
                assert api.post(_GROUPS, json={"group_id": group_id}).status_code == 204
                created.append(group_id)
            complete = api.get(_GROUPS)
            assert complete.status_code == 200
            expected = complete.json()["groups"]
            assert len(expected) >= 2
            assert len({group["instance_id"] for group in expected}) == len(expected)
            query = {"page_size": "1"}
            for index, group in enumerate(expected):
                response = api.get(secondary if index else _GROUPS, params=query)
                assert response.status_code == 200
                assert response.headers["Cache-Control"] == "no-store"
                assert response.json()["items"] == [group]
                page = response.json()["page"]
                if index + 1 == len(expected):
                    assert page == {"has_more": False, "next_cursor": None}
                else:
                    assert page["has_more"] is True and page["next_cursor"]
                    query["cursor"] = page["next_cursor"]
            delete_group(api, created[-1])
            created.pop()
            stale = api.get(secondary, params=query)
            assert stale.status_code == 422
            assert stale.headers["Cache-Control"] == "no-store"
            assert stale.json()["detail"]["issues"] == [{"path": "query.cursor", "code": "invalid_cursor"}]
        finally:
            for group_id in created:
                delete_group(api, group_id)
