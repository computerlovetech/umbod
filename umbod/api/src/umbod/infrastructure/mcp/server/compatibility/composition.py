from collections.abc import Callable
from dataclasses import dataclass, field, replace

from fastmcp.server.extensions import ExtensionRequestHandler, MethodBinding
from mcp.server.context import HandlerResult
from mcp_types import RequestParams

from .routing import Context, RoutedEvents, StaticEvents


type HandlerAdapter = Callable[[ExtensionRequestHandler], ExtensionRequestHandler]


def routed_adapter(resolve: RoutedEvents, adapt: HandlerAdapter) -> HandlerAdapter:
    def compose(handler: ExtensionRequestHandler) -> ExtensionRequestHandler:
        adapted = adapt(handler)

        async def dispatch(context: Context, params: RequestParams) -> HandlerResult:
            selected = adapted if resolve(context).uses_adapted_handler else handler
            return await selected(context, params)

        return dispatch

    return compose


@dataclass(frozen=True)
class Contribution:
    capabilities: frozenset[str]
    method_versions: frozenset[tuple[str, str]]
    adapters: tuple[HandlerAdapter, ...]


@dataclass(frozen=True)
class ServerCompatibility:
    contributions: tuple[Contribution, ...] = ()
    resolve: StaticEvents | RoutedEvents = field(default_factory=lambda: StaticEvents("native"))

    def __post_init__(self) -> None:
        capabilities: set[str] = set()
        methods: set[tuple[str, str]] = set()
        for contribution in self.contributions:
            if capabilities.intersection(contribution.capabilities):
                raise ValueError("Duplicate compatibility capability")
            if methods.intersection(contribution.method_versions):
                raise ValueError("Duplicate compatibility method version")
            capabilities.update(contribution.capabilities)
            methods.update(contribution.method_versions)

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset(key for item in self.contributions for key in item.capabilities)

    def adapt(self, handler: ExtensionRequestHandler) -> ExtensionRequestHandler:
        for contribution in self.contributions:
            for adapt in contribution.adapters:
                handler = adapt(handler)
        return handler

    def bindings(self, guarded: tuple[MethodBinding, ...]) -> tuple[MethodBinding, ...]:
        additions: dict[str, set[str]] = {}
        for contribution in self.contributions:
            for method, version in contribution.method_versions:
                additions.setdefault(method, set()).add(version)
        if additions.keys() - {binding.method for binding in guarded}:
            raise ValueError("Missing required compatibility binding")
        return tuple(_extend(binding, additions.get(binding.method, set())) for binding in guarded)


def _extend(binding: MethodBinding, versions: set[str]) -> MethodBinding:
    if not versions:
        return binding
    if binding.protocol_versions is None or versions.intersection(binding.protocol_versions):
        raise ValueError("Compatibility method version already supported")
    return replace(binding, protocol_versions=binding.protocol_versions | versions)
