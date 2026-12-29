from .composition import Contribution, ServerCompatibility
from .fastmcp import DiscoveryAliases

__all__ = ["Contribution", "DiscoveryAliases", "ServerCompatibility", "create_openai_events_compatibility"]


def create_openai_events_compatibility() -> ServerCompatibility:
    from .openai import OPENAI_EVENTS

    return ServerCompatibility((OPENAI_EVENTS,))
