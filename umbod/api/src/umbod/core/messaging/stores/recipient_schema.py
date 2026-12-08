from typing import cast

from pydantic import ConfigDict

from umbod.core.persistence import (
    Field,
    IntegerCodec,
    NonReusingIntegerKeyCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)
from umbod.proxies import Model


class RecipientEventRecord(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sequence: int
    audience_digest: str
    audience_key: str
    event_type: str
    document: str


class RecipientEventKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    sequence: int


_IDENTITY = TableIdentity("messaging_recipient_events")
RECIPIENT_EVENT_SEQUENCE = Field[RecipientEventRecord, int](
    _IDENTITY, "sequence", IntegerCodec()
)
RECIPIENT_EVENT_AUDIENCE_DIGEST = Field[RecipientEventRecord, str](
    _IDENTITY, "audience_digest", TextCodec()
)
RECIPIENT_EVENT_TYPE = Field[RecipientEventRecord, str](
    _IDENTITY, "event_type", TextCodec()
)
RECIPIENT_EVENT_AUDIENCE_KEY = Field[RecipientEventRecord, str](
    _IDENTITY, "audience_key", TextCodec()
)
_DOCUMENT = Field[RecipientEventRecord, str](_IDENTITY, "document", TextCodec())
RECIPIENT_EVENT_TABLE = Table(
    _IDENTITY,
    RowCodec(
        RecipientEventRecord,
        cast(
            tuple[Field[RecipientEventRecord, object], ...],
            (
                RECIPIENT_EVENT_SEQUENCE,
                RECIPIENT_EVENT_AUDIENCE_DIGEST,
                RECIPIENT_EVENT_AUDIENCE_KEY,
                RECIPIENT_EVENT_TYPE,
                _DOCUMENT,
            ),
        ),
    ),
    NonReusingIntegerKeyCodec(
        RecipientEventKey,
        cast(
            tuple[Field[RecipientEventRecord, object], ...], (RECIPIENT_EVENT_SEQUENCE,)
        ),
    ),
)
