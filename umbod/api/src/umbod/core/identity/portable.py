from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator


_PREFIX = "portable:"


def portable_permission_id(connector_id: UUID) -> str:
    return f"{_PREFIX}{connector_id}"


def managed_id_from_permission_id(permission_id: str) -> UUID:
    if not permission_id.startswith(_PREFIX):
        raise ValueError("Not a portable permission identity")
    connector_id = UUID(permission_id[len(_PREFIX):])
    if portable_permission_id(connector_id) != permission_id:
        raise ValueError("Not a canonical portable permission identity")
    return connector_id


def _reject_portable_namespace(connector_id: str) -> str:
    if not connector_id.startswith(_PREFIX):
        return connector_id
    try:
        managed_id_from_permission_id(connector_id)
    except ValueError:
        return connector_id
    raise ValueError("Connector ID uses the reserved portable permissions namespace")


NonPortableConnectorId = Annotated[str, AfterValidator(_reject_portable_namespace)]
