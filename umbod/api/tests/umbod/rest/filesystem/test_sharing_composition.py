from uuid import UUID

from tests.support.filesystem.managed_grants import issue_target
from umbod.config import AppConfig
from umbod.core.group_grants.registry import IdentityRegistrations
from umbod.core.groups.target import GROUP_IDENTITY
from umbod.rest.main import create_app

from .http_support import AcceptedTestVerifier, FilesystemHttp, create_directory, filesystem_client


def _access_path(http: FilesystemHttp) -> str:
    root = http.client.get("/api/me/filesystem/browse").json()["node"]["id"]
    folder = create_directory(http, UUID(root))
    return f"/api/me/filesystem/nodes/{folder.id}/access"


def test_personal_sharing_uses_only_the_owning_app_registry(
    filesystem_settings: AppConfig, filesystem_full_http: FilesystemHttp,
) -> None:
    settings = filesystem_settings.model_copy(deep=True)
    settings.admin_authentication.mode = "jwt"
    filesystem_full_http.runtime.settings.admin_authentication.mode = "jwt"
    limited = create_app(
        settings, user_verifier=AcceptedTestVerifier(), identities=IdentityRegistrations((GROUP_IDENTITY,)),
    )
    with filesystem_client(limited) as http:
        path = _access_path(http)
        assert http.client.portal is not None
        http.client.portal.call(issue_target, http.runtime.persistence_runtime.database)
        assert http.client.get(path).json()["managed_kinds"] == []
        search = http.client.get(f"{path}/recipients", params={"recipient_type": "managed", "query": "Bot"})
        assert search.json() == {"recipients": [], "has_more": False}
        default = filesystem_full_http.client.get(_access_path(filesystem_full_http))
        assert default.json()["managed_kinds"] == ["agent"]
