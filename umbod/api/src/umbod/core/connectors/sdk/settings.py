from collections.abc import Mapping
from json import dumps
from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, StrictBool, StrictInt, StrictStr
from umbod_sdk.connectors.api.settings import CONFIGURATION_FIELD_PATTERN, MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH


SettingType = Literal["string", "integer", "number", "boolean"]
SettingValue = (
    Annotated[StrictStr, Field(max_length=MAX_CONFIGURATION_VALUE_LENGTH)]
    | StrictInt | Annotated[FiniteFloat, Field(strict=True)] | StrictBool
)
ConfigurationInput = Annotated[
    dict[Annotated[StrictStr, Field(pattern=f"^{CONFIGURATION_FIELD_PATTERN}$")], SettingValue],
    Field(max_length=MAX_CONFIGURATION_FIELDS),
]


def same_settings(left: Mapping[str, object], right: Mapping[str, object]) -> bool:
    try:
        return dumps(dict(left), sort_keys=True, allow_nan=False) == dumps(dict(right), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return False
