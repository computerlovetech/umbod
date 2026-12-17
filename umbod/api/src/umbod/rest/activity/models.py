from typing import Annotated

from pydantic import ConfigDict, Field

from umbod.proxies import Model
from umbod.core.activity.collection import CollectionWindow
from umbod.core.telemetry import TelemetrySignal


_RFC3339 = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:[Zz]|[+-][0-9]{2}:[0-9]{2})$"
Timestamp = Annotated[str, Field(pattern=_RFC3339)]


class CollectionFilters(Model):
    model_config = ConfigDict(extra="forbid")

    start: Timestamp = Field(alias="from")
    end: Timestamp = Field(alias="to")
    signal: tuple[TelemetrySignal, ...] = Field(default=(), max_length=1)

    def window(self) -> CollectionWindow:
        return CollectionWindow.model_validate({"start": self.start, "end": self.end})
