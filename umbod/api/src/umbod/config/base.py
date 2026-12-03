from typing import TypeVar

from pydantic import ConfigDict, ModelWrapValidatorHandler, ValidationError
from pydantic_core import PydanticCustomError

from umbod.proxies import Model


class ConfigModel(Model):
    model_config = ConfigDict(extra="ignore")


ValidatedConfig = TypeVar("ValidatedConfig")


def validate_without_error_inputs(
    value: object, handler: ModelWrapValidatorHandler[ValidatedConfig]
) -> ValidatedConfig:
    try:
        return handler(value)
    except ValidationError as error:
        details = [
            {
                "type": PydanticCustomError(item["type"], "{message}", {"message": item["msg"]}),
                "loc": item["loc"],
            }
            for item in error.errors(include_input=False, include_context=False)
        ]
        title = error.title
    raise ValidationError.from_exception_data(title, details, hide_input=True)
