from pathlib import Path

import pytest

from messaging.models import MessagingEvent
from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.callers.models import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.messaging import (
    DatabaseRecipientEventStream,
    RecipientEventCaller,
    RecipientEventPage,
    RecipientEventRead,
    UserAudience,
)
from umbod.core.messaging.stores.recipient_schema import (
    RECIPIENT_EVENT_SEQUENCE,
    RECIPIENT_EVENT_TABLE,
)
from umbod.core.persistence import DeleteQuery, Equals, TransactionMode


@pytest.mark.asyncio
async def test_sqlite_reopen_preserves_recipient_event_and_non_reusing_sequence(
    tmp_path: Path,
) -> None:
    path = tmp_path / "recipient-events.sqlite"
    audience = UserAudience(issuer="issuer", subject="recipient")
    event = MessagingEvent(
        event_type="connector.configuration.changed", subject="durable"
    )
    runtime = await prepared_sqlite_runtime(path)
    try:
        stream = DatabaseRecipientEventStream(runtime.database)
        saved = await stream.append(audience, event)
        latest = await stream.append(audience, event)
        async with runtime.database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            await session.delete(
                RECIPIENT_EVENT_TABLE,
                DeleteQuery(Equals(RECIPIENT_EVENT_SEQUENCE, latest.sequence)),
            )
    finally:
        await runtime.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        stream = DatabaseRecipientEventStream(reopened.database)
        caller = RecipientEventCaller(
            caller=CallerContext(
                authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
                subject=SubjectIdentity(
                    issuer=DeclaredIssuer(value=audience.issuer),
                    subject=audience.subject,
                ),
            ),
            authorized_group_instances=frozenset(),
        )
        request = RecipientEventRead(audience=audience, after_sequence=0, limit=10)
        assert await stream.read(caller, request) == RecipientEventPage(events=(saved,))
        assert (await stream.append(audience, event)).sequence > latest.sequence
    finally:
        await reopened.shutdown()
