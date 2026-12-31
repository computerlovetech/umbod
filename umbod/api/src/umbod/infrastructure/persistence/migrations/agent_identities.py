import json

from umbod.core.agent_tokens.schema import AgentCredentialRow
from umbod.core.persistence.runtime import PersistenceStartupError


def _unique_fields(fields: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(fields)
    if len(result) != len(fields):
        raise ValueError("Duplicate metadata field")
    return result


def upgraded_agent_metadata(
    agent_id: str, metadata: str, group_instance_id: str, digest: str, removed: int | bool
) -> str:
    try:
        values = json.loads(metadata, object_pairs_hook=_unique_fields)
        if not isinstance(values, dict) or {"memberships", "revision"} & values.keys():
            raise ValueError("Unexpected legacy metadata")
        values["memberships"] = [{"group_id": values.pop("group_id"), "instance_id": group_instance_id}]
        values["revision"] = 1
        if values["expires_at"] is not None and not isinstance(values["expires_at"], str):
            raise ValueError("Invalid legacy expiry")
        if removed not in (0, 1):
            raise ValueError("Invalid removal flag")
        AgentCredentialRow.model_validate({
            "agent_id": agent_id, "metadata": values, "digest": digest, "removed": removed,
        })
        return json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, KeyError, TypeError):
        raise PersistenceStartupError("Invalid legacy agent credential") from None
