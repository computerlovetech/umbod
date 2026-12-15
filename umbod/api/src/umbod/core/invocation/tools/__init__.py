from importlib import import_module
from typing import Any

__all__ = [
    "ConnectorToolConfigurationSnapshot",
    "OrderedExecutionRunner",
    "OrderedToolExecutionPipeline",
    "PreparedExecution",
    "PreparedToolExecution",
    "ToolExecutionContext",
    "ToolExecutionFailed",
    "ToolExecutionOutcome",
    "ToolExecutionPipeline",
    "ToolExecutionRequest",
    "ToolExecutionSucceeded",
    "create_tool_execution_pipeline",
    "prepare_tool_execution",
]

_EXPORTS: dict[str, str] = {
    "ConnectorToolConfigurationSnapshot": ".configuration_read",
    "OrderedExecutionRunner": ".ordered_execution",
    "OrderedToolExecutionPipeline": ".execution",
    "PreparedExecution": ".ordered_execution",
    "PreparedToolExecution": ".execution",
    "ToolExecutionContext": ".execution",
    "ToolExecutionFailed": ".execution",
    "ToolExecutionOutcome": ".execution",
    "ToolExecutionPipeline": ".execution",
    "ToolExecutionRequest": ".execution",
    "ToolExecutionSucceeded": ".execution",
    "create_tool_execution_pipeline": ".execution",
    "prepare_tool_execution": ".execution",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
