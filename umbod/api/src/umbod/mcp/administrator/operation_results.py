from typing import Literal

from pydantic import ConfigDict

from umbod.core.administrator.connector_configuration import ConnectorConfigurableState
from umbod.core.administrator.connector_configuration.models import CapabilityDescriptionState, CapabilityState, ManagedGroupPermissions
from umbod.core.administrator.models import SdkReference
from umbod.core.connectors.sdk.managed.administration import SdkRuntimeDiagnostic
from umbod.core.publishing import PublishState
from umbod.core.tool_exposure import ExposureState
from umbod.proxies import Model


class SdkState(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector: SdkReference
    capability_description: CapabilityDescriptionState
    exposure: ExposureState
    direct_only: bool
    publication_state: PublishState
    ready: bool
    can_publish: bool
    can_enable: bool
    diagnostic: SdkRuntimeDiagnostic
    capabilities: tuple[CapabilityState, ...]
    group_permissions: tuple[ManagedGroupPermissions, ...]


class InspectedConnector(ConnectorConfigurableState):
    publication_state: PublishState
    can_publish: bool
    diagnostic: Literal[
        "ready", "unavailable",
        "discovery_required", "oauth_setup_required", "tool_name_conflict",
    ]
