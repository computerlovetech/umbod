from dataclasses import replace
from uuid import uuid4

from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter
from umbod.config import AppConfig
from umbod.core.filesystem import NodeMetadata
from umbod.core.filesystem.authorization.managed import ManagedFilesystemCaller
from umbod.core.filesystem.uploads.models import NoExpectedChecksum
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES, IdentityRegistration, IdentityRegistrations, ManagedCredential
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.rest.filesystem import deps
from umbod.rest.main import create_app

from .http_support import AcceptedTestVerifier, create_shared_namespace, filesystem_client


def test_mounted_put_requires_active_issuance_in_application_registry(filesystem_settings: AppConfig) -> None:
    filesystem_settings.admin_authentication.mode = "jwt"
    filesystem_settings.admin_authentication.jwks_url = "https://issuer.test/keys"
    adapter = ServiceAdapter()
    policy = replace(adapter.policy, domains=adapter.policy.domains | {"filesystem"})
    registration = IdentityRegistration(replace(adapter.registration(), policy=policy), None)
    identities = IdentityRegistrations((*DEFAULT_IDENTITIES.entries, registration))
    app = create_app(filesystem_settings, user_verifier=AcceptedTestVerifier(), identities=identities)
    with filesystem_client(app) as http:
        root = create_shared_namespace(http, "read_write").root_node_id
        runtime = http.runtime
        database = runtime.persistence_runtime.database
        client = http.client
        team = client.portal.call(DatabaseGroupInstanceLookup(database).find_group_instance, "team")
        assert team is not None
        target = client.portal.call(adapter.create, database, uuid4().hex, (team,))
        credential = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
        caller = ManagedFilesystemCaller(credential, identities.registry, "issuer")
        uploads = deps.get_filesystem_uploads(
            database, deps.get_filesystem_identity_resolver(runtime, registry=identities.registry), runtime.content,
            deps.get_filesystem_upload_limit(runtime), deps.get_filesystem_upload_clock(),
        )
        metadata = NodeMetadata(content_type="text/plain", attributes={})
        grant = client.portal.call(uploads.begin_delegated, caller, root, "notes", metadata, 1, NoExpectedChecksum())
        path = f"/api/filesystem/uploads/{grant.session.id}/transfer"
        headers = {"Content-Type": "text/plain", "X-Umbod-Upload-Token": grant.token}
        adapter.revoked = True
        denied = client.put(path, headers=headers, content=b"x")
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"
        adapter.revoked = False
        del client.headers["authorization"]
        assert client.put(path, headers=headers, content=b"x").status_code == 204
        assert client.put(path, headers=headers, content=b"x").status_code == 409
        assert client.portal.call(uploads.complete_verified, caller, grant.session.id).created
