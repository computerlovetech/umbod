import re
from typing import Literal, Self
from unicodedata import category
from urllib.parse import urlsplit

from pydantic import ConfigDict, Field, ModelWrapValidatorHandler, SecretStr, field_validator, model_validator

from umbod.config.base import ConfigModel, validate_without_error_inputs


_CONNINFO = re.compile(
    r"(?:[A-Za-z_][A-Za-z_0-9]*\s*+=\s*+(?:'(?:[^'\\]|\\.)*+'|(?!')(?:[^\s\\]|\\.)*+)(?:\s++|$))++",
    re.DOTALL,
)
_POSTGRESQL_URI_HOST = re.compile(r"(?:\[[^\[\]]+\]|[^\[\]:,]*)(?::[0-9]*)?")
_POSTGRESQL_URI_OPTION = re.compile(r"[^=]+=[^=]*")


def _valid_postgresql_uri(dsn: str) -> bool:
    if any(character.isspace() or category(character) == "Cc" for character in dsn):
        return False
    if "#" in dsn or re.search(r"%(?![0-9A-Fa-f]{2})|%00", dsn):
        return False
    try:
        uri = urlsplit(dsn)
    except ValueError:
        return False
    hosts = uri.netloc.rsplit("@", 1)[-1].split(",")
    return all(_POSTGRESQL_URI_HOST.fullmatch(host) for host in hosts) and all(
        _POSTGRESQL_URI_OPTION.fullmatch(pair) for pair in uri.query.split("&") if pair
    )


DEFAULT_POSTGRESQL_SCHEMA = "public"


class PostgreSQLOperatorFields(ConfigModel):
    connector_store_postgresql_dsn: SecretStr = SecretStr("")
    connector_store_postgresql_schema: str = DEFAULT_POSTGRESQL_SCHEMA


class PostgreSQLConnectorStoreConfig(ConfigModel):
    model_config = ConfigDict(serialize_by_alias=True, hide_input_in_errors=True)

    type: Literal["postgresql"] = "postgresql"
    dsn: SecretStr
    schema_name: str = Field(default=DEFAULT_POSTGRESQL_SCHEMA, alias="schema")

    @property
    def schema(self) -> str:
        return self.schema_name

    @property
    def is_durable(self) -> bool:
        return True

    @model_validator(mode="wrap")
    @classmethod
    def redact_validation_inputs(cls, value: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        return validate_without_error_inputs(value, handler)

    @field_validator("dsn")
    @classmethod
    def validate_dsn(cls, value: SecretStr) -> SecretStr:
        dsn = value.get_secret_value()
        if not dsn.strip():
            raise ValueError("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN is required and must not be blank")
        if dsn.startswith(("postgresql://", "postgres://")):
            valid_format = _valid_postgresql_uri(dsn)
        else:
            valid_format = _CONNINFO.fullmatch(dsn.lstrip()) is not None
        if "\x00" in dsn or not valid_format:
            raise ValueError("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN must be a PostgreSQL URI or conninfo string")
        return value

    @field_validator("schema_name")
    @classmethod
    def validate_schema(cls, value: str) -> str:
        if not value.strip() or "%" in value or "\x00" in value or len(value.encode("utf-8")) > 63:
            raise ValueError("UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA must be a nonblank PostgreSQL identifier of at most 63 UTF-8 bytes without '%' or NUL")
        return value
