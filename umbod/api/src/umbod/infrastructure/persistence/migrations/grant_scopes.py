from umbod.core.group_grants.schema import GrantKey
from umbod.core.group_grants.store import canonical_resource_key
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.grants import SkillResource

from .grant_targets import (
    CAPABILITIES,
    EXPLICIT,
    REVISIONS,
    GrantRows,
    GrantTable,
    StoredRows,
    validate_resource_identity,
)

SCOPED_EXPLICIT = GrantTable(EXPLICIT.name, EXPLICIT.key, ("resource_scope",))
SCOPED_TABLES = (SCOPED_EXPLICIT, CAPABILITIES, REVISIONS)


def _scope(grant: GrantKey) -> str:
    if grant.resource_kind == "skill":
        skill = SkillResource.model_validate_json(grant.resource_key, strict=True)
        if grant.action != "use" or canonical_resource_key(skill) != grant.resource_key:
            raise ValueError("Invalid skill grant")
        return skill.storage_scope
    validate_resource_identity(grant.resource_kind, grant.resource_key)
    return ""


def scoped_grants(records: StoredRows) -> GrantRows:
    rows: GrantRows = []
    try:
        for record in records:
            grant = GrantKey.model_validate(record)
            rows.append((
                grant.target_kind, grant.target_id, grant.resource_kind,
                grant.resource_key, grant.action, _scope(grant),
            ))
    except ValueError, TypeError, RecursionError:
        raise PersistenceStartupError("Invalid explicit grant identity or scope") from None
    return rows
