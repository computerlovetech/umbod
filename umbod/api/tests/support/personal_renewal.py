from dataclasses import dataclass

from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCaller, UnavailablePersonalCaller
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshUnsupported


class UnsupportedRenewal:
    async def renew(self, connector_id: str, expected_revision: str) -> str:
        del connector_id, expected_revision
        raise PersonalRefreshUnsupported()


@dataclass(frozen=True)
class FixedPersonalCaller:
    caller: PersonalCaller | UnavailablePersonalCaller

    async def get_caller(self) -> PersonalCaller | UnavailablePersonalCaller:
        return self.caller
