from typing import Protocol

from messaging.models import MessagingEvent, StreamEvent
from umbod.core.messaging.recipients import (
    RecipientAudience,
    RecipientEventCaller,
    RecipientEventRead,
    RecipientEventReadResult,
)


class RecipientEventStream(Protocol):
    async def append(
        self, audience: RecipientAudience, event: MessagingEvent
    ) -> StreamEvent: ...

    async def read(
        self, caller: RecipientEventCaller, request: RecipientEventRead
    ) -> RecipientEventReadResult: ...
