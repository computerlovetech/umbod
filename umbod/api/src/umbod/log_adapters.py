from __future__ import annotations

import logging
from enum import Enum, auto
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from umbod.logging import StructuredLogRecord


class UnrecognizedLog(Enum):
    OMIT = auto()


class HandledLog(Enum):
    ALREADY_REPORTED = auto()


class StructuredLogAdapter(Protocol):
    def __call__(self, record: logging.LogRecord, /) -> StructuredLogRecord | UnrecognizedLog | HandledLog: ...
