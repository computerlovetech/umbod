from typing import Union

from .models import ConnectorConfigurableState, _StrictModel


class ConfigurationError(_StrictModel):
    code: str
    message: str


class ConfigurationConflict(_StrictModel):
    target: str
    expected_revision: int
    current_revision: int


class ConfigurationSucceeded(_StrictModel):
    state: ConnectorConfigurableState


class ConfigurationRejected(_StrictModel):
    error: ConfigurationError
    conflicts: tuple[ConfigurationConflict, ...] = ()


def rejected(code: str, message: str) -> ConfigurationRejected:
    return ConfigurationRejected(error=ConfigurationError(code=code, message=message))


ConfigurationResult = Union[ConfigurationSucceeded, ConfigurationRejected]
