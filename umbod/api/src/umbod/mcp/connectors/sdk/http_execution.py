from uuid import UUID

from umbod_sdk.connectors.api.http import HttpPolicyDenied

from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationSnapshot
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.sdk.oauth import OAuthTokenProvider
from umbod.core.connectors.sdk.targets import OFFLINE_HTTP, HttpBinding
from umbod.infrastructure import SdkHttpBindingFactory, create_bound_sdk_https_transport

from .target_execution import ExecutionTarget, Revalidate


def http_execution_target(
    store: DatabaseSdkHttpAuthenticationStore, oauth: OAuthTokenProvider,
) -> ExecutionTarget[SdkHttpAuthenticationSnapshot]:
    def bind(connector_id: UUID, snapshot: SdkHttpAuthenticationSnapshot, current: Revalidate) -> HttpBinding:
        if not snapshot.targets:
            return OFFLINE_HTTP

        async def revalidate() -> None:
            if not await current():
                raise HttpPolicyDenied("SDK HTTP access denied")

        factory = SdkHttpBindingFactory(store, oauth, create_bound_sdk_https_transport)
        return factory(connector_id, snapshot, revalidate)

    return ExecutionTarget(HTTP_INVENTORY, "http_authentication_versions", store.read_in_session, bind)
