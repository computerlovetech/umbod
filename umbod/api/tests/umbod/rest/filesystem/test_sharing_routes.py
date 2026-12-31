from datetime import datetime, timezone
from itertools import product
from unittest.mock import create_autospec
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request
from pydantic import ValidationError

from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry
from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.authorization import FilesystemIdentityResolver
from umbod.core.filesystem.sharing import (
    GroupSharingRecipient, SharingRecipientSearchQuery, SharingRecipientSearchResult,
    FilesystemSharing, InvalidSharingPolicy, SharingPolicyUnavailable,
    NodePolicyView, ReplaceNodePolicy, SharingScope, SharingRecipientType,
    GroupSharingTarget, ShareNodePolicy, SharingGrantSummary, UserSharingTarget,
)
from umbod.core.persistence import Database, TransactionMode
from umbod.core.groups import RegisterGroupMetadata
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.registration import register_group_in_session
from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.identity_directory.user_models import ScopedUserSearch
from umbod.infrastructure import create_access_control_driver
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from umbod.rest.authentication.verifiers import SimulatedJwtVerifier
from umbod.rest.filesystem import deps
from umbod.rest.filesystem.deps import get_filesystem_sharing
from umbod.rest.filesystem.sharing import ReplaceNodeAccessRequest, required_recipient_type, sharing_scope

from .http_support import FilesystemHttp, SeededFilesystemHttp, alice_caller, caller_node_json, create_directory
from .test_http_contract import BASE

OPAQUE = '"' + "a" * 64 + '"'


@pytest.fixture
def sharing_http(filesystem_http: SeededFilesystemHttp) -> SeededFilesystemHttp:
    filesystem_http.runtime.settings.admin_authentication.mode = "jwt"
    return filesystem_http


@pytest.fixture
def private_node(sharing_http: SeededFilesystemHttp) -> dict[str, object]:
    return caller_node_json(sharing_http, create_directory(sharing_http, UUID(sharing_http.home_id)))


def access_path(node: dict[str, object]) -> str:
    return f"{BASE}/nodes/{node['id']}/access"


def register_recipient(http: FilesystemHttp, group_id: str) -> None:
    async def register() -> None:
        async with http.runtime.persistence_runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_group_in_session(session, group_id)

    http.client.portal.call(register)


def grant_recipient(http: FilesystemHttp, node: dict[str, object], permissions: set[Permission]) -> None:
    driver = create_access_control_driver(database=http.runtime.persistence_runtime.database)
    http.client.portal.call(driver.add_grant, AccessGrant(
        node_id=UUID(str(node["id"])),
        principal=Principal(type=PrincipalType.GROUP, issuer="issuer", id="team"),
        permissions=permissions, recursive=False,
    ))


def test_owner_can_replace_and_revoke_with_authoritative_etag(
    sharing_http: FilesystemHttp, private_node: dict[str, object],
) -> None:
    client = sharing_http.client
    path = access_path(private_node)
    initial = client.get(path, params={"recipient_type": "group"})
    assert initial.status_code == 200, initial.text
    assert set(initial.json()) == {
        "node_id", "revision", "managed_kinds", "grants", "blocked_recipients", "inheritance", "can_edit_inheritance",
    }
    assert initial.json()["inheritance"] is None
    assert initial.json()["can_edit_inheritance"] is False
    assert initial.json()["grants"] == []
    assert initial.headers["etag"] == '"' + initial.json()["revision"] + '"'
    grants = [{"recipient": {"type": "group", "group_id": "team"}, "permissions": ["discover", "share"]}]
    saved = client.put(path, params={"recipient_type": "group"}, json={"grants": grants}, headers={"If-Match": initial.headers["etag"]})
    assert saved.status_code == 200, saved.text
    assert saved.headers["etag"] != initial.headers["etag"]
    assert {key: value for key, value in saved.json().items() if key != "visible_to"} == client.get(path, params={"recipient_type": "group"}).json()
    assert saved.json()["visible_to"] == private_node["visible_to"]
    assert set(saved.json()["grants"][0]["permissions"]) == {"discover", "share"}
    current = client.get(f"{BASE}/nodes/{private_node['id']}").json()
    assert current["visible_to"] == private_node["visible_to"]
    bob = {"Authorization": "Bearer bob"}
    assert client.get(path, headers=bob).status_code == 200
    revoked = client.put(path, params={"recipient_type": "group"}, json={"grants": []}, headers={**bob, "If-Match": saved.headers["etag"]})
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["grants"] == []
    assert client.get(path, headers=bob).status_code == 403
    stale = client.put(path, params={"recipient_type": "group"}, json={"grants": grants}, headers={"If-Match": saved.headers["etag"]})
    assert stale.status_code == 412
    for response in (initial, saved, revoked, stale):
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("permissions", [{Permission.DISCOVER}, {Permission.SHARE}, set()])
def test_missing_discover_or_share_denies_before_stale_revision_and_unknown_recipient(
    sharing_http: FilesystemHttp, private_node: dict[str, object], permissions: set[Permission],
    subtests: pytest.Subtests,
) -> None:
    if permissions:
        grant_recipient(sharing_http, private_node, permissions)
    headers = {"Authorization": "Bearer bob", "If-Match": OPAQUE}
    for method, recipient_type in product(("GET", "PUT"), ("group", "user")):
        with subtests.test(method=method, recipient_type=recipient_type):
            body = {"grants": [{"recipient": {
                "type": recipient_type, f"{recipient_type}_id": "secret-unregistered",
            }, "permissions": ["read"]}]}
            params = {"recipient_type": recipient_type}
            denied = sharing_http.client.request(
                method, access_path(private_node), json=body, headers=headers, params=params,
            )
            missing = sharing_http.client.request(
                method, f"{BASE}/nodes/{uuid4()}/access", json=body, headers=headers, params=params,
            )
            assert denied.status_code == missing.status_code == 403
            assert denied.json() == missing.json()
            assert "secret" not in denied.text


@pytest.mark.parametrize("header", ["", "*", 'W/"abc"', "abc", '""', '"1"', '"abc", "def"'])
def test_sharing_preconditions_are_not_content_revisions(
    sharing_http: FilesystemHttp, private_node: dict[str, object], header: str,
) -> None:
    response = sharing_http.client.put(access_path(private_node), params={"recipient_type": "group"}, json={"grants": []}, headers={"If-Match": header})
    assert response.status_code == 422


def test_sharing_rejects_multiple_if_match_headers(
    sharing_http: FilesystemHttp, private_node: dict[str, object],
) -> None:
    path = access_path(private_node)
    response = sharing_http.client.put(path, params={"recipient_type": "group"}, json={"grants": []}, headers=[("If-Match", OPAQUE), ("If-Match", OPAQUE)])
    assert response.status_code == 422


GROUP_RECIPIENT = {"type": "group", "group_id": "team"}
GROUP_GRANT = {"recipient": GROUP_RECIPIENT, "permissions": ["read"]}


def test_group_replacement_accepts_canonical_grant() -> None:
    body = ReplaceNodeAccessRequest.model_validate({"grants": [GROUP_GRANT]})
    policy = ReplaceNodePolicy(recipient_type="group", expected_revision="r", grants=body.grants)
    assert policy.grants == (ShareNodePolicy(
        recipient=GroupSharingTarget(type="group", group_id="team"), permissions=frozenset({Permission.READ}),
    ),)


@pytest.mark.parametrize("body,location,error_type", [
    pytest.param({"groups": []}, ("groups",), "extra_forbidden", id="obsolete-groups"),
    *[pytest.param({"grants": [], field: value}, (field,), "extra_forbidden", id=field)
      for field, value in (("issuer", "evil"), ("inheritance", "independent"), ("users", []), ("recursive", True), ("expected_revision", "abc"))],
    pytest.param(
        {"grants": [{"principal": {"type": "group", "issuer": "issuer", "id": "team"}, "permissions": ["read"]}]},
        ("grants", 0, "principal"), "extra_forbidden", id="obsolete-principal",
    ),
    *[pytest.param({"grants": [{**GROUP_GRANT, field: value}]}, ("grants", 0, field), error, id=f"grant-{field}")
      for field, value, error in (("issuer", "evil", "extra_forbidden"), ("recursive", "invalid", "bool_type"),
                                  ("permissions", [], "too_short"))],
    pytest.param(
        {"grants": [{**GROUP_GRANT, "recipient": {**GROUP_RECIPIENT, "group_id": " "}}]},
        ("grants", 0, "recipient", "group", "group_id"), "value_error", id="blank-group-id",
    ),
    *[pytest.param(
        {"grants": [{**GROUP_GRANT, "recipient": {**GROUP_RECIPIENT, field: "evil"}}]},
        ("grants", 0, "recipient", "group", field), "extra_forbidden", id=f"recipient-{field}",
    ) for field in ("issuer", "recursive", "label", "user_id")],
])
def test_replace_node_access_rejects_malformed_body(
    body: dict[str, object], location: tuple[str | int, ...], error_type: str,
) -> None:
    with pytest.raises(ValidationError) as rejected:
        ReplaceNodeAccessRequest.model_validate(body)
    assert (location, error_type) in {(error["loc"], error["type"]) for error in rejected.value.errors()}


def test_unknown_managed_recipient_rejects_replacement_without_disclosing_registry_details(
    sharing_http: FilesystemHttp, private_node: dict[str, object],
) -> None:
    path = access_path(private_node)
    before = sharing_http.client.get(path)
    target = {"kind": "unknown", "target_id": uuid4().hex}
    response = sharing_http.client.put(
        path, params={"recipient_type": "managed"}, headers={"If-Match": before.headers["etag"]},
        json={"grants": [{"recipient": {"type": "managed", "target": target}, "permissions": ["read"]}]},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == {
        "code": "filesystem_sharing_invalid", "message": "Invalid filesystem sharing policy.",
    }
    assert sharing_http.client.get(path).headers["etag"] == before.headers["etag"]


def _rejected_group_replacement(
    sharing_http: FilesystemHttp, private_node: dict[str, object], body: dict[str, object],
) -> dict[str, list[dict[str, object]]]:
    path = access_path(private_node)
    before = sharing_http.client.get(path)
    assert before.status_code == 200
    response = sharing_http.client.put(path, params={"recipient_type": "group"}, json=body, headers={"If-Match": before.headers["etag"]})
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    after = sharing_http.client.get(path)
    assert after.status_code == 200
    assert after.headers["etag"] == before.headers["etag"]
    assert after.json() == before.json()
    return response.json()


def test_group_replacement_rejects_extra_authority_without_writes(
    sharing_http: FilesystemHttp, private_node: dict[str, object],
) -> None:
    body = {"grants": [GROUP_GRANT], "users": []}
    response = _rejected_group_replacement(sharing_http, private_node, body)
    error, = response["detail"]
    assert error["type"] == "extra_forbidden"
    assert error["loc"] == ["body", "users"]


@pytest.mark.parametrize("body", [
    pytest.param({"grants": [GROUP_GRANT, GROUP_GRANT]}, id="duplicate"),
    pytest.param(
        {"grants": [{"recipient": {"type": "user", "user_id": "observed"}, "permissions": ["read"]}]},
        id="wrong-recipient-type",
    ),
])
def test_invalid_group_replacement_returns_safe_error_without_writes(
    sharing_http: FilesystemHttp, private_node: dict[str, object], body: dict[str, object],
) -> None:
    response = _rejected_group_replacement(sharing_http, private_node, body)
    assert response == {"detail": [{
        "loc": ["body", "grants"], "type": "value_error", "msg": "Recipients must be unique and match recipient_type.",
    }]}


@pytest.mark.parametrize("recursive", [True, False])
def test_recursive_scope_roundtrips_and_omission_preserves_existing_scope(
    sharing_http: FilesystemHttp, private_node: dict[str, object], recursive: bool,
) -> None:
    path = access_path(private_node)
    before = sharing_http.client.get(path)
    grant = {"recipient": {"type": "group", "group_id": "team"}, "permissions": ["read"], "recursive": recursive}
    saved = sharing_http.client.put(path, params={"recipient_type": "group"}, json={"grants": [grant]}, headers={"If-Match": before.headers["etag"]})
    assert saved.status_code == 200
    assert saved.json()["grants"][0]["recursive"] is recursive
    omitted = {key: value for key, value in grant.items() if key != "recursive"}
    unchanged = sharing_http.client.put(path, params={"recipient_type": "group"}, json={"grants": [omitted]}, headers={"If-Match": saved.headers["etag"]})
    assert unchanged.status_code == 200
    assert unchanged.json()["grants"][0]["recursive"] is recursive
    assert unchanged.headers["etag"] == saved.headers["etag"]


def test_group_ids_are_exact_registered_recipients_without_automatic_creation(
    sharing_http: FilesystemHttp, private_node: dict[str, object],
) -> None:
    register_recipient(sharing_http, " Exact ")
    path = access_path(private_node)
    initial = sharing_http.client.get(path)
    rejected = sharing_http.client.put(path, params={"recipient_type": "group"}, json={"grants": [{"recipient": {"type": "group", "group_id": "Exact"}, "permissions": ["read"]}]}, headers={"If-Match": initial.headers["etag"]})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "filesystem_sharing_invalid"
    assert "Exact" not in rejected.text
    assert sharing_http.client.get(path).json() == initial.json()
    accepted = sharing_http.client.put(path, params={"recipient_type": "group"}, json={"grants": [{"recipient": {"type": "group", "group_id": " Exact "}, "permissions": ["read"]}]}, headers={"If-Match": initial.headers["etag"]})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["grants"][0]["recipient"]["group_id"] == " Exact "


@pytest.mark.parametrize("suffix", ["", "/recipients?query=team"])
@pytest.mark.parametrize("error,status,code", [
    (InvalidSharingPolicy("private group state"), 422, "filesystem_sharing_invalid"),
    (SharingPolicyUnavailable("private issuer"), 503, "filesystem_policy_unavailable"),
])
def test_domain_errors_are_sanitized(
    sharing_http: FilesystemHttp, error: Exception, status: int, code: str, suffix: str,
) -> None:
    service = create_autospec(FilesystemSharing, instance=True)
    service.inspect.side_effect = error
    service.search_recipients.side_effect = error

    def provide() -> FilesystemSharing:
        return service

    sharing_http.app.dependency_overrides[get_filesystem_sharing] = provide
    response = sharing_http.client.get(f"{BASE}/nodes/{uuid4()}/access" + suffix)
    assert response.status_code == status
    assert response.json()["detail"]["code"] == code
    assert "private" not in response.text
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("configured_issuer,local,expected_issuer", [
    (" Exact Issuer ", False, " Exact Issuer "), ("", True, "urn:umbod:local"),
])
def test_sharing_factory_is_request_scoped_with_exact_configured_issuer(
    sharing_http: FilesystemHttp, private_node: dict[str, object], monkeypatch: pytest.MonkeyPatch,
    configured_issuer: str, local: bool, expected_issuer: str,
) -> None:
    sharing_http.runtime.settings.oidc.issuer_url = configured_issuer
    if local:
        sharing_http.runtime.settings.admin_authentication.mode = "simulation"
    services: list[FilesystemSharing] = []
    factory = deps.create_filesystem_sharing

    def track(
        *, database: Database, resolver: FilesystemIdentityResolver, issuer: str, registry: GrantTargetRegistry,
    ) -> FilesystemSharing:
        assert issuer == expected_issuer
        assert database is sharing_http.runtime.persistence_runtime.database
        service = factory(database=database, resolver=resolver, issuer=issuer, registry=registry)
        services.append(service)
        return service

    monkeypatch.setattr(deps, "create_filesystem_sharing", track)
    assert sharing_http.client.get(access_path(private_node)).status_code == 200
    assert sharing_http.client.get(access_path(private_node)).status_code == 200
    assert services[0] is not services[1]


@pytest.mark.parametrize("issuer", ["", "   "])
def test_blank_configured_issuer_fails_closed(sharing_http: FilesystemHttp, issuer: str) -> None:
    sharing_http.runtime.settings.oidc.issuer_url = issuer
    response = sharing_http.client.get(f"{BASE}/nodes/{uuid4()}/access")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "filesystem_policy_unavailable"


def test_group_replacement_preserves_foreign_user_and_empty_grants(
    sharing_http: FilesystemHttp, private_node: dict[str, object],
) -> None:
    driver = create_access_control_driver(database=sharing_http.runtime.persistence_runtime.database)
    identifier = UUID(str(private_node["id"]))
    protected = [AccessGrant(
        node_id=identifier,
        principal=Principal(type=kind, issuer=issuer, id=group_id),
        permissions=set() if recursive else {Permission.READ}, recursive=recursive,
    ) for kind, issuer, group_id, recursive in (
        (PrincipalType.USER, "issuer", "bob", False),
        (PrincipalType.GROUP, "foreign", "team", False),
        (PrincipalType.GROUP, "issuer", "team", True),
    )]
    for grant in protected:
        sharing_http.client.portal.call(driver.add_grant, grant)
    path = access_path(private_node)
    initial = sharing_http.client.get(path, params={"recipient_type": "group"})
    assert initial.json()["grants"] == []
    assert initial.json()["blocked_recipients"] == [{"type": "group", "group_id": "team"}]
    collision = sharing_http.client.put(path, params={"recipient_type": "group"}, json={"grants": [{"recipient": {"type": "group", "group_id": "team"}, "permissions": ["read"]}]}, headers={"If-Match": initial.headers["etag"]})
    assert collision.status_code == 422
    revoked = sharing_http.client.put(path, params={"recipient_type": "group"}, json={"grants": []}, headers={"If-Match": initial.headers["etag"]})
    assert revoked.status_code == 200
    assert {key: value for key, value in revoked.json().items() if key != "visible_to"} == initial.json()


def test_nonadmin_owner_can_select_registered_groups_without_admin_catalogue_access(
    filesystem_full_http: FilesystemHttp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sharing_http = filesystem_full_http
    sharing_http.runtime.settings.admin_authentication.mode = "jwt"
    namespaces = deps.get_filesystem_namespaces(
        sharing_http.runtime.persistence_runtime.database, deps.get_filesystem_identity_resolver(sharing_http.runtime, registry=DEFAULT_TARGET_REGISTRY),
    )
    home = sharing_http.client.portal.call(namespaces.list, alice_caller())[0]
    private_node = caller_node_json(sharing_http, create_directory(sharing_http, home.root_node_id))

    def reject_admin_token(self: SimulatedJwtVerifier, token: str) -> JwtClaims:
        raise JwtVerificationError()

    monkeypatch.setattr(SimulatedJwtVerifier, "verify", reject_admin_token)
    management = create_group_management(sharing_http.runtime.persistence_runtime.database)
    sharing_http.client.portal.call(management.register_group_metadata, RegisterGroupMetadata(
        group_id=" Exact ", label="Display label", description="Managed collaboration",
    ))
    path = access_path(private_node)
    search_path = path + "/recipients?query=display&recipient_type=group"
    eligible = sharing_http.client.get(search_path)
    assert eligible.status_code == 200, eligible.text
    assert eligible.json() == {"recipients": [
        {"type": "group", "group_id": " Exact ", "label": "Display label"},
    ], "has_more": False}
    assert sharing_http.client.get("/api/admin/groups").status_code in (401, 403)
    assert sharing_http.client.get("/api/me/groups").status_code == 404
    grant_recipient(sharing_http, private_node, {Permission.DISCOVER, Permission.SHARE})
    assert sharing_http.client.get(search_path, headers={"Authorization": "Bearer bob"}).json() == eligible.json()
    assert sharing_http.client.get(path + "/eligible-groups").status_code == 404


@pytest.mark.parametrize("permissions", [set(), {Permission.DISCOVER}, {Permission.SHARE}])
def test_recipient_search_requires_both_permissions_and_hides_missing_target(
    sharing_http: FilesystemHttp, private_node: dict[str, object], permissions: set[Permission],
    subtests: pytest.Subtests,
) -> None:
    if permissions:
        grant_recipient(sharing_http, private_node, permissions)
    headers = {"Authorization": "Bearer bob"}
    for recipient_type in ("group", "user", "managed", ""):
        with subtests.test(recipient_type=recipient_type or "omitted"):
            params = {"query": "team"}
            if recipient_type:
                params["recipient_type"] = recipient_type
            hidden = sharing_http.client.get(access_path(private_node) + "/recipients", headers=headers, params=params)
            missing = sharing_http.client.get(f"{BASE}/nodes/{uuid4()}/access/recipients", headers=headers, params=params)
            assert hidden.status_code == missing.status_code == 403
            assert hidden.json() == missing.json()
            assert "team" not in hidden.text


class RecordingSharing:
    def __init__(self, node_id: UUID) -> None:
        self.view = NodePolicyView(node_id=node_id, revision="before", managed_kinds=("service",), grants=(), blocked_recipients=(), inheritance="ineligible", can_edit_inheritance=False)
        self.commands: list[ReplaceNodePolicy] = []
        self.scopes: list[SharingScope] = []
        self.searches: list[SharingRecipientSearchQuery] = []

    async def search_recipients(
        self, snapshot: CallerSnapshot, node_id: UUID, query: SharingRecipientSearchQuery,
    ) -> SharingRecipientSearchResult:
        assert node_id == self.view.node_id
        assert snapshot.caller
        self.searches.append(query)
        return SharingRecipientSearchResult(recipients=(GroupSharingRecipient(
            type="group", group_id=" Exact ", label="Display label",
        ),), has_more=True)

    async def inspect(self, snapshot: CallerSnapshot, node_id: UUID, scope: SharingScope) -> NodePolicyView:
        self.scopes.append(scope)
        assert node_id == self.view.node_id
        assert snapshot.caller
        return self.view

    async def replace(
        self, snapshot: CallerSnapshot, node_id: UUID, command: ReplaceNodePolicy,
    ) -> NodePolicyView:
        assert node_id == self.view.node_id
        assert snapshot.caller
        self.commands.append(command)
        self.view = NodePolicyView(
            node_id=node_id, revision="after", managed_kinds=("service",), inheritance="ineligible", can_edit_inheritance=False, grants=tuple(
                SharingGrantSummary.model_validate({
                    "recipient": {**grant.recipient.model_dump(), "label": "Authoritative label"},
                    "permissions": grant.permissions, "recursive": grant.recursive,
                }) for grant in command.grants
            ),
            blocked_recipients=(GroupSharingTarget(type="group", group_id="protected"),),
        )
        return self.view


@pytest.fixture
def recording_sharing(sharing_http: FilesystemHttp) -> RecordingSharing:
    service = RecordingSharing(uuid4())

    def provide() -> FilesystemSharing:
        return service

    sharing_http.app.dependency_overrides[get_filesystem_sharing] = provide
    return service


def test_recipient_search_passes_default_scope_and_returns_authoritative_results(
    sharing_http: FilesystemHttp, recording_sharing: RecordingSharing,
) -> None:
    service = recording_sharing
    path = f"{BASE}/nodes/{service.view.node_id}/access"
    eligible = sharing_http.client.get(path + "/recipients", params={"query": "Display"})
    assert eligible.status_code == 200
    assert eligible.json() == {"recipients": [{
        "type": "group", "group_id": " Exact ", "label": "Display label",
    }], "has_more": True}
    assert service.searches == [SharingRecipientSearchQuery(
        query="Display", scope=SharingScope(recipient_types=frozenset(("group", "user", "managed"))),
    )]
    assert "etag" not in eligible.headers
    assert eligible.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("recipient_type", ["group", "user", "managed"])
def test_routes_use_sharing_port_and_return_its_authoritative_projection(
    sharing_http: FilesystemHttp, recording_sharing: RecordingSharing, recipient_type: SharingRecipientType,
) -> None:
    service = recording_sharing
    path = f"{BASE}/nodes/{service.view.node_id}/access"
    recipient = {
        "group": {"type": "group", "group_id": " Exact "},
        "user": {"type": "user", "user_id": "observed"},
        "managed": {"type": "managed", "target": {"kind": "service", "target_id": uuid4().hex}},
    }[recipient_type]
    saved = sharing_http.client.put(path, params={"recipient_type": recipient_type}, json={"grants": [
        {"recipient": recipient, "permissions": ["read"]},
    ]}, headers={"If-Match": '"before"'})
    assert saved.status_code == 200
    assert saved.headers["etag"] == '\"after\"'
    assert {key: value for key, value in saved.json().items() if key != "visible_to"} == {**service.view.model_dump(mode="json"), "inheritance": None}
    assert len(service.commands) == 1
    assert service.commands[0].model_dump(mode="json") == {
        "recipient_type": recipient_type, "expected_revision": "before",
        "grants": [{"recipient": recipient, "permissions": ["read"], "recursive": True}],
    }


@pytest.mark.parametrize("recipient_type,expected_types", [
    ("", {"group", "user"}), ("group", {"group"}), ("user", {"user"}),
])
def test_recipient_search_returns_only_safe_matching_local_recipients(
    sharing_http: FilesystemHttp, private_node: dict[str, object], observed_user: str,
    recipient_type: str, expected_types: set[str],
) -> None:
    register_recipient(sharing_http, "reader-team")
    observe_user(sharing_http, "foreign", "private-subject", "Foreign Reader")
    params = {"query": "  ReAdEr  "}
    if recipient_type:
        params["recipient_type"] = recipient_type
    response = sharing_http.client.get(access_path(private_node) + "/recipients", params=params)
    assert response.status_code == 200, response.text
    expected = [
        {"type": "group", "group_id": "reader-team", "label": "reader-team"},
        {"type": "user", "user_id": observed_user, "label": "Bob Reader"},
    ]
    assert response.json() == {
        "recipients": [recipient for recipient in expected if recipient["type"] in expected_types],
        "has_more": False,
    }
    assert "etag" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    for secret in ("private@example.test", "foreign", "private-subject", "issuer", "description"):
        assert secret not in response.text


@pytest.mark.parametrize("query", [
    "", "query=", "query=%20%20", "query=" + "a" * 201,
    "query=team&recipient_type=invalid",
    "query=team&recipient_type=group&recipient_type=user",
])
def test_invalid_recipient_search_never_calls_port(sharing_http: FilesystemHttp, query: str) -> None:
    service = create_autospec(FilesystemSharing, instance=True)

    def provide() -> FilesystemSharing:
        return service

    sharing_http.app.dependency_overrides[get_filesystem_sharing] = provide
    response = sharing_http.client.get(f"{BASE}/nodes/{uuid4()}/access/recipients?" + query)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    service.search_recipients.assert_not_called()


def test_recipient_search_excludes_protected_collisions(
    sharing_http: FilesystemHttp, private_node: dict[str, object],
) -> None:
    register_recipient(sharing_http, "reader-team")
    driver = create_access_control_driver(database=sharing_http.runtime.persistence_runtime.database)
    sharing_http.client.portal.call(driver.add_grant, AccessGrant(
        node_id=UUID(str(private_node["id"])),
        principal=Principal(type=PrincipalType.GROUP, issuer="issuer", id="reader-team"),
        permissions=set(), recursive=True,
    ))
    response = sharing_http.client.get(access_path(private_node) + "/recipients", params={
        "query": "reader", "recipient_type": "group",
    })
    assert response.status_code == 200, response.text
    assert response.json() == {"recipients": [], "has_more": False}


@pytest.mark.parametrize("authorization", ["", "Bearer invalid"])
def test_recipient_search_rejects_unverified_authentication(
    sharing_http: FilesystemHttp, private_node: dict[str, object], authorization: str,
) -> None:
    response = sharing_http.client.get(access_path(private_node) + "/recipients", params={"query": "team"}, headers={
        "Authorization": authorization,
    })
    assert response.status_code == 401
    assert "team" not in response.text


def observe_user(http: FilesystemHttp, issuer: str, subject: str, label: str) -> str:
    async def observe() -> str:
        directory = DatabaseIdentityDirectory(http.runtime.persistence_runtime.database)
        await directory.observe(IdentityObservation(
            issuer=issuer, subject=subject, claim="filesystem_groups", groups=(), name=label,
            email="private@example.test", email_verification="verified",
            observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ))
        page = await directory.search_user_names(ScopedUserSearch(
            issuer=issuer, query=label, limit=50, excluded_subjects=frozenset(),
        ))
        return page.users[0].user_id

    return http.client.portal.call(observe)


@pytest.fixture
def observed_user(sharing_http: FilesystemHttp) -> str:
    return observe_user(sharing_http, "issuer", "bob", "Bob Reader")


@pytest.fixture
def mixed_policy(
    sharing_http: FilesystemHttp, private_node: dict[str, object], observed_user: str,
) -> dict[str, object]:
    runtime = sharing_http.runtime
    sharing = get_filesystem_sharing(
        runtime.persistence_runtime.database, deps.get_filesystem_identity_resolver(runtime, registry=DEFAULT_TARGET_REGISTRY), runtime, DEFAULT_TARGET_REGISTRY,
    )
    node_id = UUID(str(private_node["id"]))
    scope = SharingScope(recipient_types=frozenset(("group", "user")))
    portal = sharing_http.client.portal
    policy = portal.call(sharing.inspect, alice_caller(), node_id, scope)
    for recipient in (
        GroupSharingTarget(type="group", group_id="team"),
        UserSharingTarget(type="user", user_id=observed_user),
    ):
        command = ReplaceNodePolicy(
            recipient_type=recipient.type, expected_revision=policy.revision,
            grants=(ShareNodePolicy(
                recipient=recipient, permissions=frozenset((Permission.DISCOVER, Permission.READ)),
            ),),
        )
        policy = portal.call(sharing.replace, alice_caller(), node_id, command)
    return private_node


def test_get_returns_canonical_labeled_recipients_with_one_global_revision(
    sharing_http: FilesystemHttp, mixed_policy: dict[str, object],
    observed_user: str, subtests: pytest.Subtests,
) -> None:
    path = access_path(mixed_policy)
    complete = sharing_http.client.get(path)
    expected = [
        {"recipient": {"type": "group", "group_id": "team", "label": "team"}, "permissions": ["discover", "read"], "recursive": True},
        {"recipient": {"type": "user", "user_id": observed_user, "label": "Bob Reader"}, "permissions": ["discover", "read"], "recursive": True},
    ]
    assert complete.status_code == 200
    policy = complete.json()
    assert policy == {
        "node_id": mixed_policy["id"], "revision": policy["revision"],
        "managed_kinds": ["agent"], "grants": expected, "blocked_recipients": [], "inheritance": None, "can_edit_inheritance": False,
    }
    assert complete.headers["etag"] == '"' + policy["revision"] + '"'
    assert complete.headers["cache-control"] == "no-store"
    for grant in expected:
        recipient_type = grant["recipient"]["type"]
        with subtests.test(recipient_type=recipient_type):
            response = sharing_http.client.get(path, params={"recipient_type": recipient_type})
            assert response.status_code == 200
            assert response.json() == {**policy, "grants": [grant]}
            assert response.headers["etag"] == complete.headers["etag"]
            assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("recipient_type", ["group", "user"])
def test_replacement_only_removes_selected_type_and_returns_selected_view(
    sharing_http: FilesystemHttp, mixed_policy: dict[str, object], recipient_type: str,
) -> None:
    path = access_path(mixed_policy)
    before = sharing_http.client.get(path)
    response = sharing_http.client.put(
        path, params={"recipient_type": recipient_type}, json={"grants": []},
        headers={"If-Match": before.headers["etag"]},
    )
    assert response.status_code == 200
    assert response.json()["grants"] == []
    assert response.headers["etag"] != before.headers["etag"]
    complete = sharing_http.client.get(path)
    assert complete.json()["grants"] == [
        grant for grant in before.json()["grants"] if grant["recipient"]["type"] != recipient_type
    ]
    assert complete.headers["etag"] == response.headers["etag"]
    assert sharing_http.client.get(path, params={"recipient_type": recipient_type}).json() == {key: value for key, value in response.json().items() if key != "visible_to"}


def test_user_change_invalidates_group_etag_without_modifying_group_grants(
    sharing_http: FilesystemHttp, mixed_policy: dict[str, object],
) -> None:
    path = access_path(mixed_policy)
    groups = sharing_http.client.get(path, params={"recipient_type": "group"})
    users = sharing_http.client.put(
        path, params={"recipient_type": "user"}, json={"grants": []},
        headers={"If-Match": groups.headers["etag"]},
    )
    assert users.status_code == 200
    stale = sharing_http.client.put(
        path, params={"recipient_type": "group"}, json={"grants": []},
        headers={"If-Match": groups.headers["etag"]},
    )
    assert stale.status_code == 412
    current = sharing_http.client.get(path, params={"recipient_type": "group"})
    assert current.json()["grants"] == groups.json()["grants"]
    assert current.headers["etag"] == users.headers["etag"]
    assert stale.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method,query", [
    ("GET", "recipient_type=group&recipient_type=user"),
    ("PUT", "recipient_type="),
    ("PUT", "recipient_type=invalid"),
    ("PUT", "recipient_type=GROUP"),
    ("PUT", "recipient_type=group&recipient_type=user"),
    ("PUT", "recipient_type=user&recipient_type=user"),
    ("PUT", "recipient_type=group&recipient_type=group"),
    ("PUT", "recipient_type=%20group%20"),
])
def test_recipient_scope_parser_rejects_invalid_queries(method: str, query: str) -> None:
    request = Request({"type": "http", "method": method, "query_string": query.encode("ascii")})
    parse = sharing_scope if method == "GET" else required_recipient_type
    with pytest.raises(HTTPException) as error:
        parse(request)
    assert error.value.status_code == 422
    assert error.value.detail[0]["loc"] == ["query", "recipient_type"]


@pytest.mark.parametrize("method,query", [
    ("GET", "recipient_type=group&recipient_type=user"),
    ("PUT", "recipient_type=user&recipient_type=user"),
    ("PUT", "recipient_type=invalid"),
    pytest.param("PUT", "", id="missing-put-scope"),
])
def test_invalid_recipient_query_is_rejected_without_mutation(
    sharing_http: FilesystemHttp, mixed_policy: dict[str, object], method: str, query: str,
) -> None:
    path = access_path(mixed_policy)
    before = sharing_http.client.get(path)
    assert before.status_code == 200
    response = sharing_http.client.request(
        method, path + "?" + query, json={"grants": []},
        headers={"If-Match": before.headers["etag"]},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "recipient_type"]
    assert response.headers["cache-control"] == "no-store"
    after = sharing_http.client.get(path)
    assert after.json() == before.json()
    assert after.headers["etag"] == before.headers["etag"]


@pytest.mark.parametrize("recipient_type", ["group", "user"])
def test_valid_recipient_scope_still_requires_if_match(
    sharing_http: FilesystemHttp, mixed_policy: dict[str, object], recipient_type: str,
) -> None:
    path = access_path(mixed_policy)
    before = sharing_http.client.get(path)
    response = sharing_http.client.put(path, params={"recipient_type": recipient_type}, json={"grants": []})
    assert response.status_code == 428
    assert response.json()["detail"]["code"] == "filesystem_precondition_required"
    assert sharing_http.client.get(path).json() == before.json()


@pytest.mark.parametrize("invalid_kind", ["duplicate", "mismatch", "label"])
def test_user_replacement_rejects_duplicate_mismatched_or_response_recipients(
    sharing_http: FilesystemHttp, mixed_policy: dict[str, object], observed_user: str, invalid_kind: str,
) -> None:
    path = access_path(mixed_policy)
    before = sharing_http.client.get(path)
    recipient = {"type": "user", "user_id": observed_user}
    if invalid_kind == "mismatch":
        recipient = {"type": "group", "group_id": "team"}
    if invalid_kind == "label":
        recipient["label"] = "Bob Reader"
    grants = [{"recipient": recipient, "permissions": ["read"]}] * (2 if invalid_kind == "duplicate" else 1)
    response = sharing_http.client.put(
        path, params={"recipient_type": "user"}, json={"grants": grants},
        headers={"If-Match": before.headers["etag"]},
    )
    assert response.status_code == 422
    assert sharing_http.client.get(path).json() == before.json()


@pytest.mark.parametrize("invalid_identity", ["subject", "foreign_issuer", "unknown"])
def test_user_targets_resolve_only_observed_ids_in_the_exact_configured_issuer(
    sharing_http: FilesystemHttp, private_node: dict[str, object], observed_user: str, invalid_identity: str,
) -> None:
    identifier = {
        "subject": "bob", "unknown": "never-observed",
        "foreign_issuer": observe_user(sharing_http, " issuer ", "bob", "Foreign Bob"),
    }[invalid_identity]
    assert observed_user != "bob"
    path = access_path(private_node)
    before = sharing_http.client.get(path)
    response = sharing_http.client.put(
        path, params={"recipient_type": "user"},
        json={"grants": [{"recipient": {"type": "user", "user_id": identifier}, "permissions": ["read"]}]},
        headers={"If-Match": before.headers["etag"]},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "filesystem_sharing_invalid"
    assert "Foreign Bob" not in response.text
    assert sharing_http.client.get(path).json() == before.json()


def test_observed_user_id_binds_to_subject_for_direct_authorization_and_revocation(
    sharing_http: FilesystemHttp, private_node: dict[str, object], observed_user: str,
) -> None:
    path = access_path(private_node)
    before = sharing_http.client.get(path)
    saved = sharing_http.client.put(
        path, params={"recipient_type": "user"},
        json={"grants": [{"recipient": {"type": "user", "user_id": observed_user}, "permissions": ["discover", "share"]}]},
        headers={"If-Match": before.headers["etag"]},
    )
    assert saved.status_code == 200, saved.text
    bob = {"Authorization": "Bearer bob"}
    assert sharing_http.client.get(path, headers=bob).status_code == 200
    revoked = sharing_http.client.put(
        path, params={"recipient_type": "user"}, json={"grants": []},
        headers={**bob, "If-Match": saved.headers["etag"]},
    )
    assert revoked.status_code == 200
    assert sharing_http.client.get(path, headers=bob).status_code == 403


@pytest.mark.parametrize("query,types", [
    ("", frozenset(("group", "user", "managed"))),
    ("?recipient_type=managed", frozenset(("managed",))),
    ("?recipient_type=group", frozenset(("group",))),
    ("?recipient_type=user", frozenset(("user",))),
])
def test_inspection_passes_explicit_sharing_scope_to_port(
    sharing_http: FilesystemHttp, recording_sharing: RecordingSharing, query: str, types: frozenset[SharingRecipientType],
) -> None:
    service = recording_sharing
    response = sharing_http.client.get(f"{BASE}/nodes/{service.view.node_id}/access" + query)
    assert response.status_code == 200
    assert response.headers["etag"] == '"before"'
    assert service.scopes == [SharingScope(recipient_types=types)]
    assert service.commands == []


def test_user_replacement_preserves_empty_foreign_and_unobserved_grants(
    sharing_http: FilesystemHttp, private_node: dict[str, object], observed_user: str,
) -> None:
    driver = create_access_control_driver(database=sharing_http.runtime.persistence_runtime.database)
    identifier = UUID(str(private_node["id"]))
    protected = [
        AccessGrant(
            node_id=identifier, principal=Principal(type=PrincipalType.USER, issuer=issuer, id=subject),
            permissions=set() if recursive else {Permission.READ}, recursive=recursive,
        )
        for issuer, subject, recursive in (
            ("issuer", "bob", True), ("foreign", "bob", False),
            ("issuer", "unobserved-subject", False),
        )
    ]
    for grant in protected:
        sharing_http.client.portal.call(driver.add_grant, grant)
    path = access_path(private_node)
    before = sharing_http.client.get(path)
    users = sharing_http.client.get(path, params={"recipient_type": "user"})
    assert users.json()["grants"] == []
    assert users.json()["blocked_recipients"] == [{"type": "user", "user_id": observed_user}]
    groups = sharing_http.client.get(path, params={"recipient_type": "group"})
    assert groups.json()["blocked_recipients"] == []
    assert users.headers["etag"] == groups.headers["etag"] == before.headers["etag"]
    collision = sharing_http.client.put(
        path, params={"recipient_type": "user"},
        json={"grants": [{"recipient": {"type": "user", "user_id": observed_user}, "permissions": ["read"]}]},
        headers={"If-Match": before.headers["etag"]},
    )
    assert collision.status_code == 422
    unchanged = sharing_http.client.put(
        path, params={"recipient_type": "user"}, json={"grants": []},
        headers={"If-Match": before.headers["etag"]},
    )
    assert unchanged.status_code == 200
    assert {key: value for key, value in unchanged.json().items() if key != "visible_to"} == users.json()
    assert unchanged.headers["etag"] == before.headers["etag"]
