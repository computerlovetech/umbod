from enum import Enum

from ...personal.oauth.callback import validate_callback_uri
from .validation import validated_url


class CallbackURLPolicy(Enum):
    STRICT = "strict"
    LOCAL_SIMULATION = "local_simulation"


def validate_callback_url(value: str, policy: CallbackURLPolicy) -> None:
    if not value.startswith("http://"):
        validated_url(value)
        return
    if policy is not CallbackURLPolicy.LOCAL_SIMULATION:
        raise ValueError("Invalid callback URL")
    validate_callback_uri(value)
