from typing import Literal

from pydantic import ConfigDict

from umbod.core.administrator.connector_configuration import ConnectorConfigurableState
from umbod.core.administrator.connector_configuration.models import CapabilityDescriptionState, CapabilityState
from umbod.core.administrator.models import PortableReference
from umbod.core.connectors.portable.managed.administration import PortableRuntimeDiagnostic
from umbod.core.publishing import PublishState
from umbod.core.tool_exposure import ExposureState
from umbod.proxies import Model


class PortableState(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector: PortableReference
    capability_description: CapabilityDescriptionState
    exposure: ExposureState
    publication_state: PublishState
    ready: bool
    can_publish: bool
    can_enable: bool
    diagnostic: PortableRuntimeDiagnostic
    capabilities: tuple[CapabilityState, ...]


class InspectedConnector(ConnectorConfigurableState):
    publication_state: PublishState
    can_publish: bool
    diagnostic: Literal[
        "ready", "unavailable", "not_configured", "invalid_configuration",
        "discovery_required", "oauth_setup_required", "tool_name_conflict",
    ]
