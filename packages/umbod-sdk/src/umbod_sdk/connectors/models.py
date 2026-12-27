from enum import Enum
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_serializer

NonEmptyString = Annotated[str, StringConstraints(min_length=1)]


class CheckMessage(Enum):
    ABSENT = None


class ConnectorConfigurationCheckResult(BaseModel):
    valid: bool
    message: NonEmptyString | CheckMessage = CheckMessage.ABSENT
    field_messages: dict[NonEmptyString, NonEmptyString] = Field(default_factory=dict)

    @field_serializer("message")
    def serialize_message(self, message: NonEmptyString | CheckMessage) -> NonEmptyString | None:
        return None if message is CheckMessage.ABSENT else message
