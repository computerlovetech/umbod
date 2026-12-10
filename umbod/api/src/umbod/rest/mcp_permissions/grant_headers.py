from typing import Annotated

from fastapi import Header, Request
from fastapi.exceptions import RequestValidationError

from umbod.core.groups.models import GroupInstanceId


GROUP_INSTANCE_HEADER = "Group-Instance"
GROUP_INSTANCE_DESCRIPTION = (
    "Opaque identity of the registered group instance, not a permission revision."
)


def require_group_instance(
    request: Request,
    instance_id: Annotated[
        GroupInstanceId,
        Header(alias=GROUP_INSTANCE_HEADER, description=GROUP_INSTANCE_DESCRIPTION),
    ],
) -> GroupInstanceId:
    if len(request.headers.getlist(GROUP_INSTANCE_HEADER)) != 1:
        raise RequestValidationError(
            [{"loc": ("header", GROUP_INSTANCE_HEADER), "type": "value_error"}]
        )
    return instance_id
