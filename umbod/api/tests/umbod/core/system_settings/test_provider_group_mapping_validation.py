import pytest
from pydantic import TypeAdapter, ValidationError

from umbod.core.system_settings.provider_group_mappings import ProviderGroupMappingsChange

_CHANGE = TypeAdapter(ProviderGroupMappingsChange)
_PAIR = {"external_value": "staff", "group_id": "team"}
_OTHER = {"external_value": "staff", "group_id": "other"}
_SET = {"operation": "set", "expected_revision": "a" * 64}
_EDIT = {"operation": "edit", "expected_revision": "a" * 64}
_DUPLICATE = "duplicate_provider_group_mapping"


@pytest.mark.parametrize("change", [
    pytest.param({**_SET, "mappings": [_OTHER, _PAIR]}, id="set"),
    pytest.param({**_EDIT, "add": [_PAIR], "remove": [_OTHER]}, id="disjoint-edit"),
])
def test_change_accepts_distinct_pairs_with_the_same_external_value(change: dict[str, object]) -> None:
    assert _CHANGE.validate_python(change).model_dump(mode="json") == change


@pytest.mark.parametrize("pair, field, error_type", [
    pytest.param({"external_value": "staff"}, "group_id", "missing", id="missing-group"),
    pytest.param({**_PAIR, "group_id": " \t "}, "group_id", "value_error", id="blank-group"),
    pytest.param({**_PAIR, "group_id": 1}, "group_id", "string_type", id="numeric-group"),
    pytest.param({"group_id": "team"}, "external_value", "missing", id="missing-external"),
    pytest.param({**_PAIR, "external_value": " \t "}, "external_value", "value_error", id="blank-external"),
    pytest.param({**_PAIR, "external_value": 1}, "external_value", "string_type", id="numeric-external"),
    pytest.param({**_PAIR, "external_value": "\ud800"}, "external_value", "value_error", id="set-surrogate"),
    pytest.param({**_PAIR, "claim": "groups"}, "claim", "extra_forbidden", id="claim"),
    pytest.param({**_PAIR, "issuer": "https://issuer.example/"}, "issuer", "extra_forbidden", id="issuer"),
    pytest.param({**_PAIR, "private-input": "private-input"}, "private-input", "extra_forbidden", id="private-field"),
])
def test_set_rejects_invalid_pair_at_its_input_index(pair: dict[str, object], field: str, error_type: str) -> None:
    with pytest.raises(ValidationError) as caught:
        _CHANGE.validate_python({**_SET, "mappings": [_OTHER, pair]})

    assert [(error["loc"], error["type"]) for error in caught.value.errors()] == [
        (("set", "mappings", 1, field), error_type)
    ]


@pytest.mark.parametrize("change, location, error_type", [
    pytest.param(
        {"operation": "set", "mappings": [_PAIR]}, ("set", "expected_revision"), "missing", id="missing-revision",
    ),
    pytest.param(_SET, ("set", "mappings"), "missing", id="missing-mappings"),
    pytest.param({**_SET, "mappings": {}}, ("set", "mappings"), "tuple_type", id="object-mappings"),
    pytest.param({**_SET, "mappings": None}, ("set", "mappings"), "tuple_type", id="null-mappings"),
    pytest.param(
        {**_SET, "mappings": [_PAIR], "unknown": True}, ("set", "unknown"), "extra_forbidden", id="unknown-set-key",
    ),
    pytest.param({**_EDIT, "remove": [_PAIR], "extra": 1}, ("edit", "extra"), "extra_forbidden", id="unknown-edit-key"),
    pytest.param(
        {**_EDIT, "add": [{**_PAIR, "external_value": "\ud800"}]},
        ("edit", "add", 0, "external_value"), "value_error", id="edit-add-surrogate",
    ),
    pytest.param({**_SET, "mappings": [_PAIR, _PAIR]}, ("set", "mappings"), _DUPLICATE, id="duplicate-set"),
    pytest.param({**_EDIT, "add": [_PAIR, _PAIR]}, ("edit", "add"), _DUPLICATE, id="duplicate-add"),
    pytest.param({**_EDIT, "remove": [_PAIR, _PAIR]}, ("edit", "remove"), _DUPLICATE, id="duplicate-remove"),
    pytest.param(_EDIT, ("edit",), "empty_provider_group_mappings_edit", id="empty-edit"),
    pytest.param(
        {**_EDIT, "add": [_PAIR], "remove": [_PAIR]},
        ("edit",), "overlapping_provider_group_mappings", id="overlapping-edit",
    ),
])
def test_invalid_change_reports_only_the_expected_error(
    change: dict[str, object], location: tuple[str | int, ...], error_type: str,
) -> None:
    with pytest.raises(ValidationError) as caught:
        _CHANGE.validate_python(change)

    assert [(error["loc"], error["type"]) for error in caught.value.errors()] == [(location, error_type)]
