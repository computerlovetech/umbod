from typing import Annotated

from fastapi import Depends

from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.configuration.persistence import TextCipher
from umbod.core.connectors.native.registry import ConnectorRegistry
from umbod.core.connectors.native.setup import NativeSetupService
from umbod.core.connectors.setup import utc_now
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


def get_connector_registry(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ConnectorRegistry:
    return dependency_factories.connector_registry.create()


def get_native_setup_service(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    registry: Annotated[ConnectorRegistry, Depends(get_connector_registry)],
) -> NativeSetupService:
    return NativeSetupService(factories.persistence_runtime.database, registry, credential_encryption_available=factories.connector_ciphers.bearer_encryption_available, clock=utc_now)


def get_configuration_cipher(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> TextCipher:
    return factories.connector_ciphers.configuration


async def get_connector_current_configuration_store(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ConnectorCurrentConfigurationStore:
    await dependency_factories.persistence_runtime.readiness.ensure_ready()
    return await dependency_factories.connector_current_configuration_store.create()
