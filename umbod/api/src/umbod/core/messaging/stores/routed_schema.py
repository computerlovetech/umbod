from typing import cast

from pydantic import ConfigDict

from umbod.core.persistence import (
    Field,
    IntegerCodec,
    KeyCodec,
    NonReusingIntegerKeyCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)
from umbod.proxies import Model


class OccurrenceKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    position: int


class OccurrenceRecord(OccurrenceKey):
    document: str


class DeliveryKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    destination_digest: str
    position: int


class DeliveryRecord(DeliveryKey):
    destination: str


class RoutedHeadKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stream: str


class RoutedHeadRecord(RoutedHeadKey):
    position: int


_OCCURRENCE = TableIdentity("messaging_routed_occurrences")
OCCURRENCE_POSITION = Field[OccurrenceRecord, int](
    _OCCURRENCE, "position", IntegerCodec()
)
_OCCURRENCE_DOCUMENT = Field[OccurrenceRecord, str](
    _OCCURRENCE, "document", TextCodec()
)
OCCURRENCE_TABLE = Table(
    _OCCURRENCE,
    RowCodec(
        OccurrenceRecord,
        cast(
            tuple[Field[OccurrenceRecord, object], ...],
            (OCCURRENCE_POSITION, _OCCURRENCE_DOCUMENT),
        ),
    ),
    NonReusingIntegerKeyCodec(
        OccurrenceKey,
        cast(tuple[Field[OccurrenceRecord, object], ...], (OCCURRENCE_POSITION,)),
    ),
)

_DELIVERY = TableIdentity("messaging_routed_deliveries")
DELIVERY_DIGEST = Field[DeliveryRecord, str](
    _DELIVERY, "destination_digest", TextCodec()
)
DELIVERY_DESTINATION = Field[DeliveryRecord, str](_DELIVERY, "destination", TextCodec())
DELIVERY_POSITION = Field[DeliveryRecord, int](_DELIVERY, "position", IntegerCodec())
_DELIVERY_KEY_FIELDS = cast(
    tuple[Field[DeliveryRecord, object], ...], (DELIVERY_DIGEST, DELIVERY_POSITION)
)
DELIVERY_TABLE = Table(
    _DELIVERY,
    RowCodec(
        DeliveryRecord,
        (
            *_DELIVERY_KEY_FIELDS,
            cast(Field[DeliveryRecord, object], DELIVERY_DESTINATION),
        ),
    ),
    KeyCodec(DeliveryKey, _DELIVERY_KEY_FIELDS),
)

_HEAD = TableIdentity("messaging_routed_head")
HEAD_STREAM = Field[RoutedHeadRecord, str](_HEAD, "stream", TextCodec())
_HEAD_POSITION = Field[RoutedHeadRecord, int](_HEAD, "position", IntegerCodec())
HEAD_TABLE = Table(
    _HEAD,
    RowCodec(
        RoutedHeadRecord,
        cast(
            tuple[Field[RoutedHeadRecord, object], ...], (HEAD_STREAM, _HEAD_POSITION)
        ),
    ),
    KeyCodec(
        RoutedHeadKey, cast(tuple[Field[RoutedHeadRecord, object], ...], (HEAD_STREAM,))
    ),
)

ROUTED_EVENT_TABLES = (OCCURRENCE_TABLE, DELIVERY_TABLE, HEAD_TABLE)
