from dataclasses import dataclass
from collections.abc import Callable, Iterator
from typing import Literal, Protocol

import pytest
from fastapi.testclient import TestClient

from tests.umbod.rest.mcp_permissions.assignable_support import discover_shared_tools
from tests.support.connector_grant_http import patch_connector_grants
from tests.support.connector_permissions import connector_permissions_from_assignments, permission_grants
from tests.umbod.rest.groups.deletion_review_http import GroupDeletionHttp
from umbod.core.permissions.domain import (
    ConnectorToolRef,
    GroupPermissionSet,
    UpdateGroupPermissionsRequest,
)
from tests.persistence_runtime import create_inmemory_runtime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories
from umbod.rest.settings import APISettings


PermissionGroupChangeStatus = Literal["applied", "rejected"]


@dataclass(frozen=True)
class PermissionGroupChangeResult:
    status: PermissionGroupChangeStatus
    group_id: str
    message: str | None = None


class PermissionGroupListing(Protocol):
    list_permission_groups: Callable[[], tuple[GroupPermissionSet, ...]]


class PermissionGroupReader(Protocol):
    get_permission_group: Callable[[str], GroupPermissionSet]


class PermissionGroupRegistration(Protocol):
    register_permission_group: Callable[[str], PermissionGroupChangeResult]


class PermissionGroupDeletion(Protocol):
    delete_permission_group: Callable[[str], PermissionGroupChangeResult]


@dataclass(frozen=True)
class PermissionGroupAdminPorts:
    listing: PermissionGroupListing
    reader: PermissionGroupReader
    registration: PermissionGroupRegistration
    deletion: PermissionGroupDeletion


class ExistingGroupPermissionManagement(Protocol):
    update_group_permissions: Callable[[UpdateGroupPermissionsRequest], PermissionGroupChangeResult]


class ApplicationPermissionGroupsDsl:
    def __init__(
        self,
        registry: PermissionGroupAdminPorts,
        permissions: ExistingGroupPermissionManagement,
    ) -> None:
        self.registry = registry
        self.permissions = permissions

    def register_empty_group(self, group_id: str) -> None:
        result = self.registry.registration.register_permission_group(group_id)

        assert result.status == "applied"
        assert self.registry.reader.get_permission_group(group_id) == GroupPermissionSet(
            group_id=group_id, connector_ids=(), capabilities=()
        )
        assert group_id in _visible_group_ids(self.registry.listing)

    def grant_permissions_to_new_group(self, group_id: str, tool: ConnectorToolRef) -> None:
        self.register_empty_group(group_id)
        result = self.permissions.update_group_permissions(
            permission_grants(group_id, (tool.connector_id,), (tool.as_capability(),))
        )

        assert result.status == "applied"
        assert self.registry.reader.get_permission_group(group_id) == GroupPermissionSet(
            group_id=group_id, connector_ids=(tool.connector_id,), capabilities=(tool.as_capability(),)
        )
        assert group_id in _visible_group_ids(self.registry.listing)

    def deletion_is_rejected_for_group_with_connector_permission(
        self, group_id: str, connector_id: str
    ) -> None:
        self.register_empty_group(group_id)
        self.permissions.update_group_permissions(permission_grants(group_id, (connector_id,), ()))

        result = self.registry.deletion.delete_permission_group(group_id)

        assert result.status == "rejected"
        assert result.message == "group_in_use"
        assert self.registry.reader.get_permission_group(group_id) == GroupPermissionSet(
            group_id=group_id, connector_ids=(connector_id,), capabilities=()
        )

    def deletion_is_rejected_for_group_with_tool_permission(
        self, group_id: str, tool: ConnectorToolRef
    ) -> None:
        self.register_empty_group(group_id)
        self.permissions.update_group_permissions(permission_grants(group_id, (), (tool.as_capability(),)))

        result = self.registry.deletion.delete_permission_group(group_id)

        assert result.status == "rejected"
        assert result.message == "group_in_use"
        assert self.registry.reader.get_permission_group(group_id) == GroupPermissionSet(
            group_id=group_id, connector_ids=(), capabilities=(tool.as_capability(),)
        )

class FastApiPermissionGroupDriver:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def list_permission_groups(self) -> tuple[GroupPermissionSet, ...]:
        response = self.client.get("/api/admin/groups")
        response.raise_for_status()
        return tuple(
            self.get_permission_group(group["group_id"]) for group in response.json()["groups"]
        )

    def get_permission_group(self, group_id: str) -> GroupPermissionSet:
        response = self.client.get("/api/admin/permissions/group-grants", params={"group_id": group_id})
        response.raise_for_status()
        return connector_permissions_from_assignments(response.json())

    def register_permission_group(self, group_id: str) -> PermissionGroupChangeResult:
        response = self.client.post("/api/admin/groups", json={"group_id": group_id})
        if response.status_code >= 400:
            return PermissionGroupChangeResult(
                status="rejected", group_id=group_id, message=response.json().get("detail")
            )
        assert response.status_code == 204
        return PermissionGroupChangeResult(status="applied", group_id=group_id, message=None)

    def delete_permission_group(self, group_id: str) -> PermissionGroupChangeResult:
        review = GroupDeletionHttp(self.client, group_id)
        response = review.prepare()
        if response.status_code >= 400:
            return PermissionGroupChangeResult(
                status="rejected", group_id=group_id, message=response.json()["detail"]["code"]
            )
        review.approve(response)
        return PermissionGroupChangeResult(status="applied", group_id=group_id, message=None)

    def update_group_permissions(
        self, request: UpdateGroupPermissionsRequest
    ) -> PermissionGroupChangeResult:
        connectors = [
            {"connector_id": update.connector_id, "permission_status": update.permission_status}
            for update in request.connectors
        ]
        capabilities = [
            {
                "connector_id": update.capability.connector_id,
                "capability_kind": update.capability.capability_kind,
                "capability_key": update.capability.capability_key,
                "permission_status": update.permission_status,
            }
            for update in request.capabilities
        ]
        patch_connector_grants(
            self.client, request.group_id, {"connectors": connectors, "capabilities": capabilities},
        )
        return PermissionGroupChangeResult(status="applied", group_id=request.group_id, message=None)


class FastApiPermissionGroupAuthorizationDriver:
    def __init__(self, client: TestClient) -> None:
        self.client = client

    def non_admin_can_register_permission_group(self, group_id: str) -> bool:
        return self.client.post("/api/admin/groups", json={"group_id": group_id}).status_code not in (
            401,
            403,
        )

    def non_admin_can_delete_permission_group(self, group_id: str) -> bool:
        response = GroupDeletionHttp(self.client, group_id).prepare()
        assert response.json() == {"detail": {"code": "not_found"}}
        return response.status_code != 404


def _visible_group_ids(registry: PermissionGroupListing) -> tuple[str, ...]:
    return tuple(group.group_id for group in registry.list_permission_groups())


@pytest.fixture
def dsl(
    admin_driver: FastApiPermissionGroupDriver,
    admin_factories: ConnectorApiDependencyFactories,
) -> ApplicationPermissionGroupsDsl:
    discover_shared_tools(admin_driver.client, admin_factories.persistence_runtime)
    return ApplicationPermissionGroupsDsl(
        registry=PermissionGroupAdminPorts(
            listing=admin_driver, reader=admin_driver, registration=admin_driver, deletion=admin_driver
        ),
        permissions=admin_driver,
    )


def test_grant_to_registered_group(dsl: ApplicationPermissionGroupsDsl) -> None:
    dsl.grant_permissions_to_new_group("engineering", ConnectorToolRef("test", "echo"))


def test_deleting_a_group_with_connector_permissions_is_rejected(
    dsl: ApplicationPermissionGroupsDsl,
) -> None:
    dsl.deletion_is_rejected_for_group_with_connector_permission("support", "test")


def test_deleting_a_group_with_tool_permissions_is_rejected(
    dsl: ApplicationPermissionGroupsDsl,
) -> None:
    dsl.deletion_is_rejected_for_group_with_tool_permission(
        "engineering", ConnectorToolRef("test", "echo")
    )


def test_non_admin_cannot_register_or_delete_permission_groups(
) -> None:
    settings = APISettings(
        admin_authentication={
            "mode": "jwt", "jwt_header_name": "X-Forwarded-Access-Token",
            "jwks_url": "https://identity.example.com/.well-known/jwks.json",
            "membership_claim": "groups", "required_membership": "umbod-admins",
        },
        connector_store={"type": "inmemory"},
    )
    with TestClient(create_app(settings=settings)) as client:
        authorization = FastApiPermissionGroupAuthorizationDriver(client)
        assert authorization.non_admin_can_register_permission_group("future-team") is False
        assert authorization.non_admin_can_delete_permission_group("future-team") is False


@pytest.fixture
def admin_factories() -> ConnectorApiDependencyFactories:
    settings = APISettings(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        connector_store={"type": "inmemory"},
    )
    return ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime())


@pytest.fixture
def admin_driver(admin_factories: ConnectorApiDependencyFactories) -> Iterator[FastApiPermissionGroupDriver]:
    with TestClient(create_app_with_dependency_factories(admin_factories)) as client:
        yield FastApiPermissionGroupDriver(client)
