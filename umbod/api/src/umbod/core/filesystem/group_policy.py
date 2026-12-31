from collections.abc import Sequence

from pydantic import ConfigDict, Field, field_validator

from umbod.proxies import Model

from .models import AccessGrant, Permission


class GroupPolicy(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group_id: str
    permissions: frozenset[Permission] = Field(min_length=1)

    @field_validator("group_id")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Policy keys must be nonblank")
        return value


def canonical_grants(grants: Sequence[AccessGrant]) -> list[dict[str, object]]:
    ordered = sorted(grants, key=lambda grant: (
        grant.principal.type, grant.principal.issuer, grant.principal.id,
    ))
    return [
        {
            **grant.model_dump(mode="json", exclude={"permissions", "rights_version"}),
            **({"rights_version": grant.rights_version} if grant.rights_version == "v2" else {}),
            "permissions": sorted(grant.permissions),
        }
        for grant in ordered
    ]
