from datetime import datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ValidationError

from umbod.core.telemetry.analytics import (
    DimensionGroup,
    LogDimension,
    MissingDimensionValue,
    PresentDimensionValue,
    TimeRange,
)


def test_times_normalize_to_utc() -> None:
    start = datetime(2025, 1, 1, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    period = TimeRange(start=start, end=start + timedelta(hours=1))
    expected = datetime(2025, 1, 1, tzinfo=timezone.utc)
    assert (period.start, period.end) == (expected, expected + timedelta(hours=1))
    assert period.start.tzinfo is period.end.tzinfo is timezone.utc


@pytest.mark.parametrize("value", [
    {"kind": "present"},
    {"kind": "present", "value": 1},
    {"kind": "missing", "value": ""},
])
def test_dimension_group_rejects_malformed_values(value: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DimensionGroup.model_validate({"dimension": "source", "value": value})


MODEL_CASES: tuple[BaseModel, ...] = (
    TimeRange(
        start=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end=datetime(2025, 1, 2, tzinfo=timezone.utc),
    ),
    MissingDimensionValue(kind="missing"),
    PresentDimensionValue(kind="present", value=""),
    DimensionGroup(dimension=LogDimension.SOURCE, value=MissingDimensionValue(kind="missing")),
)


@pytest.mark.parametrize("model", MODEL_CASES, ids=lambda model: type(model).__name__)
def test_all_models_forbid_extra_fields_and_are_frozen(model: BaseModel) -> None:
    with pytest.raises(ValidationError):
        type(model).model_validate(model.model_dump() | {"unknown": True})
    field = next(iter(type(model).model_fields))
    with pytest.raises(ValidationError):
        setattr(model, field, getattr(model, field))
