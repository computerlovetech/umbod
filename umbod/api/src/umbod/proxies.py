from typing import TypeIs

from pydantic import BaseModel as PydanticModel


class Model(PydanticModel):
    pass


def is_pydantic_model_class(value: object) -> TypeIs[type[PydanticModel]]:
    return isinstance(value, type) and issubclass(value, PydanticModel)


__all__ = [
    "Model",
    "PydanticModel",
    "is_pydantic_model_class",
]
