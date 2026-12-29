from dataclasses import replace

from .composition import Contribution, ServerCompatibility, routed_adapter
from .fastmcp import DiscoveryAliases
from .routing import Eligibility, EventsAdapterMapping, RoutedEvents, StaticEvents

__all__ = [
    "Contribution", "DiscoveryAliases", "ServerCompatibility",
    "create_openai_events_compatibility", "create_routed_events_compatibility",
]


def create_openai_events_compatibility() -> ServerCompatibility:
    from .openai import OPENAI_EVENTS

    return ServerCompatibility((OPENAI_EVENTS,), StaticEvents("openai"))


def create_routed_events_compatibility(mapping: EventsAdapterMapping, eligible: Eligibility) -> ServerCompatibility:
    from .openai import OPENAI_EVENTS

    resolve = RoutedEvents(mapping, eligible)
    adapters = tuple(routed_adapter(resolve, adapt) for adapt in OPENAI_EVENTS.adapters)
    return ServerCompatibility((replace(OPENAI_EVENTS, adapters=adapters),), resolve)
