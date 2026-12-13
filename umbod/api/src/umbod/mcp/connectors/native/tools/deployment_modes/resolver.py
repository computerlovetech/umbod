from umbod.mcp.connectors.native.tools.deployment_modes.codemode.deployment import (
    CodeModeConnectorToolDeploymentFactory,
)
from umbod.mcp.connectors.native.tools.deployment_modes.contract import (
    ConnectorToolDeploymentFactory,
    ConnectorToolExposureMode,
)
from umbod.mcp.connectors.native.tools.deployment_modes.direct.deployment import (
    DirectConnectorToolDeploymentFactory,
)
from umbod.mcp.connectors.native.tools.deployment_modes.deferred.deployment import (
    DeferredConnectorToolDeploymentFactory,
)


def connector_tool_deployment_factory(
    exposure_mode: ConnectorToolExposureMode,
    code_execution_timeout_seconds: float,
    maximum_uploaded_file_bytes: int,
) -> ConnectorToolDeploymentFactory:
    factories: dict[ConnectorToolExposureMode, ConnectorToolDeploymentFactory] = {
        "direct": DirectConnectorToolDeploymentFactory(maximum_uploaded_file_bytes),
        "deferred": DeferredConnectorToolDeploymentFactory(),
        "codemode": CodeModeConnectorToolDeploymentFactory(code_execution_timeout_seconds),
    }
    return factories[exposure_mode]
