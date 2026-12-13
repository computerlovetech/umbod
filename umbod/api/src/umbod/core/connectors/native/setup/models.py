from dataclasses import dataclass, field
from typing import Literal

from umbod.core.connectors.setup import NeedsAttention, SetupFailure, SetupReceipt
from umbod.proxies import Model


class NativeField(Model):
    name: str
    type: Literal["string", "integer", "number", "boolean"]
    required: bool
    secret: bool


@dataclass(frozen=True, slots=True)
class NativeInspection:
    revision: str
    configuration_saved: bool
    fields: tuple[NativeField, ...]


@dataclass(frozen=True, slots=True)
class NativePending(SetupReceipt):
    connector_id: str


@dataclass(frozen=True, slots=True)
class NativeReview(SetupReceipt):
    connector_id: str
    connector_name: str
    fields: tuple[NativeField, ...]
    settings: dict[str, str] = field(repr=False)
    configuration_saved: bool


@dataclass(frozen=True, slots=True)
class NativeReady(SetupReceipt):
    connector_id: str


@dataclass(frozen=True, slots=True)
class NativeFreshCredentialsRequired:
    pass


type NativeResult = NativePending | NativeReady | NeedsAttention | SetupFailure
type BrowserResult = NativeReview | NativeReady | NeedsAttention | SetupFailure
