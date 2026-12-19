from contextvars import ContextVar
from dataclasses import dataclass

from pydantic import SecretStr

from ..models import DiscoveryAdmission, DiscoveryResult, OAuthCredentialState
from ..probe import DiscoverDownstreamTools, DownstreamDiscovery


@dataclass(slots=True)
class _DiscoveryCredentials:
    admission: DiscoveryAdmission

    def rotated(self, connector_id: str, expected: SecretStr, replacement: SecretStr) -> None:
        credential = self.admission.credential
        if not isinstance(credential, OAuthCredentialState):
            return
        if credential.connector_id != connector_id or credential.authorization != expected:
            return
        rotated = credential.model_copy(update={"authorization": replacement})
        self.admission = self.admission.model_copy(update={
            "credential": rotated, "aggregate_revision": self.admission.aggregate_revision + 1,
        })


_active_discovery = ContextVar[_DiscoveryCredentials | None]("active_downstream_discovery", default=None)


def record_persisted_rotation(connector_id: str, expected: SecretStr, replacement: SecretStr) -> None:
    active = _active_discovery.get()
    if active is not None:
        active.rotated(connector_id, expected, replacement)


async def discover_admitted(
    discovery: DownstreamDiscovery, admission: DiscoveryAdmission,
) -> tuple[DiscoveryAdmission, DiscoveryResult]:
    credentials = _DiscoveryCredentials(admission)
    with _active_discovery.set(credentials):
        result = await discovery.discover(
            DiscoverDownstreamTools(definition=admission.definition, credential=admission.credential),
        )
    return credentials.admission, result
