import json

import pytest
from pydantic import ValidationError

from umbod.config import OperatorSettings, load_app_config_without_env_file
from umbod.core.connectors.sdk.targets.read_policy import ReadOperation


_VARIABLE = "UMBOD_CONNECTOR_READ_OPERATIONS"
_ENTRY = {
    "source_sha256": "a" * 64,
    "target_id": "books",
    "operation_id": "details",
    "origin": "https://books.example",
}


def test_read_access_is_empty_without_operator_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_VARIABLE, raising=False)
    assert load_app_config_without_env_file().connector_read_operations == frozenset()


def test_read_operations_are_private_frozen_operator_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_VARIABLE, json.dumps([_ENTRY]))
    for settings in (OperatorSettings(_env_file=None), load_app_config_without_env_file()):
        assert settings.connector_read_operations == frozenset({ReadOperation.model_validate(_ENTRY)})
        assert "connector_read_operations" not in settings.model_dump()
        assert _ENTRY["origin"] not in repr(settings)


@pytest.mark.parametrize("value", [
    "", "null", "{}", "bad json", "[false]", "[{}]", json.dumps(_ENTRY),
    json.dumps([_ENTRY]).replace('"books"', '"books", "target_id": "other"'),
    *(json.dumps([{**_ENTRY, **change}]) for change in (
        {"source_sha256": "*"}, {"source_sha256": "A" * 64}, {"source_sha256": "0" * 63},
        {"target_id": "*"}, {"operation_id": "book*"}, {"operation_id": 1}, {"approved": True},
        {"origin": "http://books.example"}, {"origin": "https://*.example"},
        {"origin": "https://BOOKS.example"}, {"origin": "https://books.example/"},
        {"origin": "https://user@books.example"}, {"origin": "https://books.example:443"},
        {"origin": "https://127.0.0.1"}, {"origin": "https://books.example/path"},
    )),
])
def test_malformed_read_policy_rejects_configuration(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_VARIABLE, value)
    with pytest.raises(ValidationError):
        OperatorSettings(_env_file=None)
