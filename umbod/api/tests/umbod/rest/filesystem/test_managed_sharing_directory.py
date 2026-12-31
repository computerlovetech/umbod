from dataclasses import dataclass
from uuid import UUID

from tests.support.filesystem.managed_grants import issue_target
from tests.umbod.core.permissions.connector_grants.service_target import NonLoginAdapter
from umbod.core.group_grants.contracts import DirectoryEntry, GrantTargetRegistry, TargetRegistration
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.rest.mcp_permissions.dependencies import get_target_registry

from .http_support import SeededFilesystemHttp, create_directory


@dataclass(frozen=True)
class _Directory:
    entry: DirectoryEntry

    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]:
        return (self.entry,) if limit > 0 and query.casefold() in self.entry.label.casefold() else ()

    async def lookup(self, target_ids: frozenset[str]) -> tuple[DirectoryEntry, ...]:
        return (self.entry,) if self.entry.target.target_id in target_ids else ()


def test_sharer_can_select_non_login_recipient_and_preserve_it_when_directory_is_removed(
    filesystem_http: SeededFilesystemHttp,
) -> None:
    http = filesystem_http
    http.runtime.settings.admin_authentication.mode = "jwt"
    client = http.client
    assert client.portal is not None
    database = http.runtime.persistence_runtime.database
    agent = client.portal.call(issue_target, database)
    adapter = NonLoginAdapter()
    recipient = client.portal.call(adapter.create, database, agent.target_id, ())
    registration = TargetRegistration(
        adapter.kind, adapter.policy, adapter.resolve, verify=None,
        directory=lambda _: _Directory(DirectoryEntry(recipient, "Bot")),
    )
    registry = GrantTargetRegistry((*DEFAULT_TARGET_REGISTRY.adapters, registration))
    http.app.dependency_overrides[get_target_registry] = lambda: registry
    folder = create_directory(http, UUID(http.home_id))
    path = f"/api/me/filesystem/nodes/{folder.id}/access"
    managed = {"recipient_type": "managed"}
    targets = [{"type": "managed", "target": target.model_dump()} for target in (agent, recipient)]
    search = client.get(f"{path}/recipients", params={**managed, "query": "Bot"})
    assert search.json() == {"recipients": [{**target, "label": "Bot"} for target in targets], "has_more": False}

    initial = client.get(path, params=managed)
    assert initial.json()["managed_kinds"] == [agent.kind, recipient.kind]
    grants = [
        {"recipient": targets[0], "permissions": ["discover"]},
        {"recipient": targets[1], "permissions": ["delete", "discover", "read", "share", "write"], "recursive": False},
    ]
    saved = client.put(path, params=managed, headers={"If-Match": initial.headers["etag"]}, json={"grants": grants})
    assert saved.status_code == 200, saved.text
    del http.app.dependency_overrides[get_target_registry]
    limited = client.get(path, params=managed)
    assert limited.json()["blocked_recipients"] == [targets[1]]
    assert limited.json()["grants"] == [
        {**grants[0], "recipient": {**targets[0], "label": "Bot"}, "recursive": True},
    ]
    cleared = client.put(path, params=managed, headers={"If-Match": limited.headers["etag"]}, json={"grants": []})
    assert cleared.status_code == 200, cleared.text

    http.app.dependency_overrides[get_target_registry] = lambda: registry
    assert client.get(path, params=managed).json()["grants"] == [
        {**grants[1], "recipient": {**targets[1], "label": "Bot"}},
    ]
