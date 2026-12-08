import json
from base64 import b64encode
from hashlib import sha256
from typing import assert_never

from messaging.models import MessagingEvent, StreamEvent
from umbod.core.callers.models import (
    AuthenticationProvenance,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.messaging.ports import RecipientEventStream
from umbod.core.messaging.recipients import (
    GroupAudience,
    RecipientAudience,
    RecipientEventCaller,
    RecipientEventPage,
    RecipientEventRead,
    RecipientEventReadDenied,
    RecipientEventReadResult,
    RecipientGroupNotCurrent,
    UserAudience,
)
from umbod.core.messaging.stores.recipient_schema import (
    RECIPIENT_EVENT_AUDIENCE_DIGEST,
    RECIPIENT_EVENT_AUDIENCE_KEY,
    RECIPIENT_EVENT_SEQUENCE,
    RECIPIENT_EVENT_TABLE,
    RECIPIENT_EVENT_TYPE,
    RecipientEventRecord,
)
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    Equals,
    GeneratedIntegerKeyInsertCommand,
    GreaterThan,
    OneOf,
    OrderBy,
    Query,
    ReadSession,
    TransactionMode,
)


def _audience_key(audience: RecipientAudience) -> str:
    match audience:
        case UserAudience(issuer=issuer, subject=subject):
            parts = ("user", issuer, subject)
        case GroupAudience(group=group):
            parts = ("group", group.group_id, group.instance_id)
        case _:
            assert_never(audience)

    serialized = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return b64encode(serialized.encode("utf-8", errors="surrogatepass")).decode("ascii")


def _audience_digest(key: str) -> str:
    return sha256(key.encode("ascii")).hexdigest()


async def _is_current_group(session: ReadSession, audience: GroupAudience) -> bool:
    return await read_group_instance(session, audience.group.group_id) == audience.group


async def append_recipient_event_in_session(
    session: DatabaseSession, audience: RecipientAudience, event: MessagingEvent
) -> StreamEvent:
    if isinstance(audience, GroupAudience) and not await _is_current_group(
        session, audience
    ):
        raise RecipientGroupNotCurrent(
            f"Group {audience.group.group_id!r} is not its current registered instance"
        )
    validated = MessagingEvent.model_validate(event.model_dump(warnings=False))
    key = _audience_key(audience)
    record = RecipientEventRecord(
        sequence=0,
        audience_digest=_audience_digest(key),
        audience_key=key,
        event_type=validated.event_type,
        document=validated.model_dump_json(),
    )
    sequence = await session.insert_generated_integer_key(
        RECIPIENT_EVENT_TABLE,
        GeneratedIntegerKeyInsertCommand(record, RECIPIENT_EVENT_SEQUENCE),
    )
    return StreamEvent(sequence=sequence, event=validated)


async def _may_read(
    session: ReadSession, caller: RecipientEventCaller, audience: RecipientAudience
) -> bool:
    identity = caller.caller.subject
    if (
        caller.caller.authentication != AuthenticationProvenance.UPSTREAM_VERIFIED
        or not isinstance(identity, SubjectIdentity)
        or not isinstance(identity.issuer, DeclaredIssuer)
    ):
        return False

    if isinstance(audience, UserAudience):
        return (identity.issuer.value, identity.subject) == (
            audience.issuer,
            audience.subject,
        )

    return (
        bool(identity.issuer.value.strip() and identity.subject.strip())
        and audience.group in caller.authorized_group_instances
        and await _is_current_group(session, audience)
    )


def _page_query(
    request: RecipientEventRead,
) -> Query[RecipientEventRecord, RecipientEventRecord]:
    key = _audience_key(request.audience)
    predicates = (
        Equals(RECIPIENT_EVENT_AUDIENCE_DIGEST, _audience_digest(key)),
        Equals(RECIPIENT_EVENT_AUDIENCE_KEY, key),
        GreaterThan(RECIPIENT_EVENT_SEQUENCE, request.after_sequence),
    )
    type_filters = (
        (OneOf(RECIPIENT_EVENT_TYPE, request.event_types),)
        if request.event_types
        else ()
    )
    return Query(
        filter=AllOf((*predicates, *type_filters)),
        projection=AllFields(),
        ordering=OrderBy((RECIPIENT_EVENT_SEQUENCE,)),
        limit=request.limit,
    )


class DatabaseRecipientEventStream(RecipientEventStream):
    def __init__(self, database: Database) -> None:
        self._database = database

    async def append(
        self, audience: RecipientAudience, event: MessagingEvent
    ) -> StreamEvent:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            return await append_recipient_event_in_session(session, audience, event)

    async def read(
        self, caller: RecipientEventCaller, request: RecipientEventRead
    ) -> RecipientEventReadResult:
        async with self._database.read_session() as session:
            if not await _may_read(session, caller, request.audience):
                return RecipientEventReadDenied()
            records = await session.find_many(
                RECIPIENT_EVENT_TABLE, _page_query(request)
            )
        return RecipientEventPage(
            events=tuple(
                StreamEvent(
                    sequence=record.sequence,
                    event=MessagingEvent.model_validate_json(record.document),
                )
                for record in records
            )
        )
