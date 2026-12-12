from datetime import UTC, datetime
from uuid import uuid4

from umbod.core.persistence import Database

from .defaults import get_default_configuration
from .service import AgentBehaviourService
from .store import DatabaseAgentBehaviourStore


def utc_now() -> datetime:
    return datetime.now(UTC)


def create_agent_behaviour_service(database: Database) -> AgentBehaviourService:
    return create_agent_behaviour_service_with_defaults(database, reporting_enabled=False)


def create_agent_behaviour_service_with_defaults(database: Database, *, reporting_enabled: bool) -> AgentBehaviourService:
    defaults = get_default_configuration().model_copy(update={"reporting_enabled": reporting_enabled})
    return AgentBehaviourService(DatabaseAgentBehaviourStore(database, defaults), utc_now, uuid4)
