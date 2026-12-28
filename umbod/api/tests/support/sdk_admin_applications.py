from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from tests.support.admin_applications import admin_application, admin_runtime
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.system_settings import SetSetting, SettingsNamespace, create_system_settings_service_with_defaults
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.sdk_runtime import open_admin_sdk_runtime
from umbod.rest.setup_privacy import SetupPrivacyMiddleware
from umbod.rest.settings import APISettings


@asynccontextmanager
async def _sdk_runtime(settings: APISettings) -> AsyncIterator[dict[str, object]]:
    async with admin_runtime(settings) as state, open_admin_sdk_runtime() as runtime:
        yield {**state, "admin_sdk_runtime": runtime}


def sdk_admin_application(admin: FastAPI, settings: APISettings) -> FastAPI:
    app = admin_application(admin, settings, runtime=_sdk_runtime)
    app.add_middleware(SetupPrivacyMiddleware)
    return app


class SdkAdminClient(TestClient):
    def __init__(
        self, app: ASGIApp, factories: ConnectorApiDependencyFactories | None = None, *,
        base_url: str = "http://testserver", follow_redirects: bool = True,
    ) -> None:
        super().__init__(app, base_url=base_url, follow_redirects=follow_redirects)
        self._factories = factories

    @property
    def factories(self) -> ConnectorApiDependencyFactories:
        if self._factories is not None:
            return self._factories
        return self.app_state[DEPENDENCY_FACTORIES_STATE_KEY]

    def set_sdk_authoring(self, enabled: bool) -> None:
        assert self.portal is not None
        self.portal.call(self.patch_sdk_authoring, enabled)

    async def patch_sdk_authoring(self, enabled: bool) -> None:
        factories = self.factories
        service = create_system_settings_service_with_defaults(
            factories.persistence_runtime.database, defaults=ConfiguredSystemSettingsDefaults(factories.settings),
        )
        namespace = SettingsNamespace.SDK_CONNECTORS
        current = await service.get_namespace("administrator", namespace)
        saved = await service.patch_namespace(
            "administrator", namespace, current.revision, (SetSetting(key="enabled", value=enabled),),
        )
        assert next(setting.value for setting in saved.settings if setting.key == "enabled") is enabled
