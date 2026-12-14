import re
from collections.abc import Mapping
from typing import Literal

from pydantic import ConfigDict, Field, SecretStr

from umbod.proxies import Model

_BEARER_TOKEN68 = re.compile(r"[A-Za-z0-9._~+/-]+=*")


class NoTrustedAuthorization(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["none"] = "none"


class TrustedBearerAuthorization(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["bearer"] = "bearer"
    token: SecretStr
    protected_values: tuple[SecretStr, ...] = Field(default_factory=tuple, exclude=True, repr=False)


class TrustedHeaderAuthorization(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["header_token"] = "header_token"
    tokens: dict[str, SecretStr]


type TrustedAuthorization = NoTrustedAuthorization | TrustedBearerAuthorization | TrustedHeaderAuthorization


def is_bearer_token68(value: str) -> bool:
    return _BEARER_TOKEN68.fullmatch(value) is not None


def apply_trusted_authorization(
    headers: Mapping[str, str], authorization: TrustedAuthorization,
) -> dict[str, str]:
    result = {name: value for name, value in headers.items() if name.lower() != "authorization"}
    if isinstance(authorization, TrustedBearerAuthorization):
        result["Authorization"] = f"Bearer {authorization.token.get_secret_value()}"
    elif isinstance(authorization, TrustedHeaderAuthorization):
        result.update({name: token.get_secret_value() for name, token in authorization.tokens.items()})
    return result
