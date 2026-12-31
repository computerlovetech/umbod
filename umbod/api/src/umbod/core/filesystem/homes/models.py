from pydantic import ConfigDict, field_validator

from umbod.proxies import Model

from ..models import NodeId, Principal, PrincipalType


class HomeBinding(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    user: Principal
    node_id: NodeId

    @field_validator("user")
    @classmethod
    def validate_user(cls, user: Principal) -> Principal:
        if user.type != PrincipalType.USER:
            raise ValueError("Only users have legacy home bindings")
        return user
