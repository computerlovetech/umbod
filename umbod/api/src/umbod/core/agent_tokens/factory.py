from umbod.core.administrator import AdministratorAccess
from umbod.core.credential_expiry import SystemCredentialClock
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import Database

from .generation import SecureAgentCredentialGenerator
from .service import AgentCredentialService, AgentCredentialVerifier
from .store import DatabaseAgentCredentialStore


def create_agent_credential_service(
    database: Database,
    access: AdministratorAccess,
    *, registry: GrantTargetRegistry,
) -> AgentCredentialService:
    return AgentCredentialService(
        access=access,
        groups=DatabaseGroupInstanceLookup(database),
        store=DatabaseAgentCredentialStore(database, registry=registry),
        clock=SystemCredentialClock(),
        generator=SecureAgentCredentialGenerator(),
    )


def create_agent_credential_verifier(
    database: Database, *, registry: GrantTargetRegistry,
) -> AgentCredentialVerifier:
    return AgentCredentialVerifier(
        groups=DatabaseGroupInstanceLookup(database),
        store=DatabaseAgentCredentialStore(database, registry=registry),
        clock=SystemCredentialClock(),
    )
