from importlib import import_module
from typing import Any

__all__ = [
    "CodeModeConnectorToolDeploymentFactory",
]


def __getattr__(name: str) -> Any:
    if name == "CodeModeConnectorToolDeploymentFactory":
        value = getattr(
            import_module(
                "umbod.mcp.connectors.native.tools.deployment_modes.codemode.deployment"
            ),
            name,
        )
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
