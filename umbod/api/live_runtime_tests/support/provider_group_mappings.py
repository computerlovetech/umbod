from typing import Any

import httpx2

from live_runtime_tests.support.mcp import checked

MAPPINGS = "/api/admin/system-settings/provider-group-mappings"


def restore_mappings(admin: httpx2.Client, original: dict[str, Any], expected_revision: str) -> None:
    if original["source"] == "built_in_default":
        command = {"operation": "reset", "expected_revision": expected_revision}
    else:
        assert original["source"] == "admin_override"
        command = {"operation": "set", "expected_revision": expected_revision, "mappings": original["mappings"]}
    restored = checked(admin.patch(MAPPINGS, json=command))
    assert restored == original
