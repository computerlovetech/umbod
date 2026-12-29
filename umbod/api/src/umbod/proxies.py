from collections.abc import Mapping
from typing import TypeIs

from pydantic import BaseModel as PydanticModel


class Model(PydanticModel):
    pass


def is_pydantic_model_class(value: object) -> TypeIs[type[PydanticModel]]:
    return isinstance(value, type) and issubclass(value, PydanticModel)


def read_model_field(value: object, key: str) -> object:
    if isinstance(value, Mapping):
        return value.get(key)
    if isinstance(value, PydanticModel):
        return vars(value).get(key, (value.model_extra or {}).get(key))
    return None


__all__ = [
    "Model",
    "PydanticModel",
    "is_pydantic_model_class",
    "read_model_field",
]
