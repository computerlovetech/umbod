from collections.abc import Callable

from fastapi import APIRouter, FastAPI
from starlette._utils import get_route_path
from starlette.routing import Match, Mount
from starlette.types import Scope

from umbod.build_identity import UMBOD_RELEASE
from umbod.config.group_membership import ConfiguredGroupMembershipSource
from umbod.core.group_grants.contracts import GrantTargetRegistry
from umbod.rest.mcp_permissions.dependencies import get_target_registry
from umbod.rest.authentication.membership import get_group_membership_source
from umbod.rest.errors import personal_internal_error
from umbod.rest.factories import SubApiAppFactory
from umbod.rest.filesystem_administration import router as administration_router

from .download_transfers import router as download_router
from .routes import router as personal_router
from .runtime import FilesystemRestRuntime, get_filesystem_runtime
from .upload_transfers import router as upload_router


FILESYSTEM_PREFIX = "/filesystem"
TRANSFER_MOUNT_PATH = "/api/filesystem"


class FilesystemMount(Mount):
    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http" and get_route_path(scope) == self.path:
            return super().matches({**scope, "path": scope["path"] + "/"})
        return super().matches(scope)


class FilesystemRestAppFactory:
    def __init__(self, runtime: FilesystemRestRuntime) -> None:
        self.runtime = runtime

    @staticmethod
    def personal_route_descriptions() -> APIRouter:
        return _route_descriptions(personal_router)

    @staticmethod
    def admin_route_descriptions() -> APIRouter:
        return _route_descriptions(administration_router)

    def mount_personal(
        self, parent: FastAPI, membership: ConfiguredGroupMembershipSource,
        provide_target_registry: Callable[[], GrantTargetRegistry],
    ) -> None:
        app = self._scoped_app("umbod-filesystem-personal-api", personal_router)

        def provide_membership_source() -> ConfiguredGroupMembershipSource:
            return membership

        app.dependency_overrides[get_group_membership_source] = provide_membership_source
        app.dependency_overrides[get_target_registry] = provide_target_registry
        app.add_exception_handler(Exception, personal_internal_error)
        parent.routes.append(FilesystemMount(FILESYSTEM_PREFIX, app=app))

    def mount_admin(self, parent: FastAPI) -> None:
        app = self._scoped_app("umbod-filesystem-admin-api", administration_router)
        parent.routes.append(FilesystemMount(FILESYSTEM_PREFIX, app=app))

    def mount_transfer(
        self, parent: FastAPI, provide_target_registry: Callable[[], GrantTargetRegistry],
    ) -> None:
        app = SubApiAppFactory(title="umbod-filesystem-transfer-api", router=upload_router).create()
        app.include_router(download_router)
        app.dependency_overrides[get_filesystem_runtime] = self._provide_runtime
        app.dependency_overrides[get_target_registry] = provide_target_registry
        parent.mount(TRANSFER_MOUNT_PATH, app)

    def _scoped_app(self, title: str, router: APIRouter) -> FastAPI:
        app = FastAPI(title=title, version=UMBOD_RELEASE, openapi_url=None, docs_url=None, redoc_url=None)
        app.include_router(router)
        app.dependency_overrides[get_filesystem_runtime] = self._provide_runtime
        return app

    def _provide_runtime(self) -> FilesystemRestRuntime:
        return self.runtime


def _route_descriptions(router: APIRouter) -> APIRouter:
    descriptions = APIRouter()
    descriptions.include_router(router, prefix=FILESYSTEM_PREFIX)
    return descriptions
