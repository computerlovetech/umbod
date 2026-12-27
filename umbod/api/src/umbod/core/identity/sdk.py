from re import fullmatch
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator


_PREFIX = "sdk:"
SDK_PERMISSION_ID_PATTERN = "^" + _PREFIX + r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def sdk_permission_id(connector_id: UUID) -> str:
    return f"{_PREFIX}{connector_id}"


def managed_id_from_permission_id(permission_id: str) -> UUID:
    if not fullmatch(SDK_PERMISSION_ID_PATTERN, permission_id):
        raise ValueError("Not a canonical SDK permission identity")
    return UUID(permission_id.removeprefix(_PREFIX))


def _reject_sdk_namespace(connector_id: str) -> str:
    if fullmatch(SDK_PERMISSION_ID_PATTERN, connector_id):
        raise ValueError("Connector ID uses the reserved SDK permissions namespace")
    return connector_id


NonSdkConnectorId = Annotated[str, AfterValidator(_reject_sdk_namespace)]
