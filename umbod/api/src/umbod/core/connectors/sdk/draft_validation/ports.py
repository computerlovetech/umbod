from typing import Protocol

from ..source import ConnectorSource
from .models import ValidationOutcome


class DraftValidationUnavailable(RuntimeError):
    pass


class DraftValidatorStartupUnavailable(DraftValidationUnavailable):
    pass


class DraftSourceValidator(Protocol):
    @property
    def profile_id(self) -> str: ...

    async def validate(self, source: ConnectorSource) -> ValidationOutcome: ...
