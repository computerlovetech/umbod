from uuid import UUID

from umbod.core.messaging import journal
from umbod.core.persistence import DatabaseSession, ReadSession

from ..events.models import Change, ChangeKind
from .event_codec import ChangeDocument

_STREAM = "filesystem"


def _topic(kind: ChangeKind, node_id: UUID) -> str:
    return f"{kind.value}:{node_id}"


async def append_change(session: DatabaseSession, change: Change) -> None:
    document = ChangeDocument.from_change(change)
    await journal.append(
        session,
        stream=_STREAM,
        topics=(_topic(document.kind, document.node_id),),
        document=document.model_dump_json(),
    )


async def high_watermark(session: ReadSession) -> int:
    return await journal.current_position(session, stream=_STREAM)


async def read_changes(
    session: ReadSession,
    *,
    kind: ChangeKind,
    node_id: UUID,
    after: int,
    through: int,
    limit: int,
) -> list[Change]:
    entries = await journal.read(
        session,
        stream=_STREAM,
        topic=_topic(kind, node_id),
        after=after,
        through=through,
        limit=limit,
    )
    return [
        ChangeDocument.model_validate_json(entry.document, strict=True).change(
            position=entry.position, kind=kind, node_id=node_id,
        )
        for entry in entries
    ]
