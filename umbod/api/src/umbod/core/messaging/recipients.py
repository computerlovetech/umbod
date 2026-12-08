from typing import Annotated

from pydantic import AfterValidator, ConfigDict, Field

from messaging.models import MessagingEventType, StreamEvent
from umbod.core.callers.models import CallerContext
from umbod.core.groups.models import GroupInstance
from umbod.proxies import Model


def _require_nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Identity component must not be blank")
    return value


_IdentityComponent = Annotated[
    str, Field(strict=True), AfterValidator(_require_nonblank)
]
_PageInteger = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


class UserAudience(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer: _IdentityComponent
    subject: _IdentityComponent


class GroupAudience(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    group: GroupInstance


RecipientAudience = UserAudience | GroupAudience


class RecipientEventCaller(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    caller: CallerContext
    authorized_group_instances: frozenset[GroupInstance]


class RecipientEventRead(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    audience: RecipientAudience
    after_sequence: _PageInteger
    limit: _PageInteger
    event_types: tuple[MessagingEventType, ...] = ()


class RecipientEventPage(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    events: tuple[StreamEvent, ...]


class RecipientEventReadDenied(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RecipientGroupNotCurrent(ValueError):
    pass


RecipientEventReadResult = RecipientEventPage | RecipientEventReadDenied
