from typing import Any

import httpx2

from live_runtime_tests.support.deletion import approve_action, prepare_mapping_reset
from live_runtime_tests.support.mcp import checked

MAPPINGS = "/api/admin/system-settings/provider-group-mappings"


def restore_mappings(admin: httpx2.Client, original: dict[str, Any], expected_revision: str) -> None:
    if original["source"] == "built_in_default":
        review = checked(prepare_mapping_reset(admin, expected_revision))
        if review == original:
            return
        assert review["operation"] == "reset_provider_group_mappings" and review["status"] == "pending"
        assert review["target"]["revision"] == expected_revision
        approve_action(admin, review, original)
        return
    assert original["source"] == "admin_override"
    command = {"operation": "set", "expected_revision": expected_revision, "mappings": original["mappings"]}
    restored = checked(admin.patch(MAPPINGS, json=command))
    assert restored == original
