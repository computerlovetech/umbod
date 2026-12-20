from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from umbod.core.telemetry.genai import (
    UNAVAILABLE,
    Activity,
    Evidence,
    Fact,
    Harness,
    Kind,
    Outcome,
)
from umbod.core.telemetry.genai.usage import standard_usage
from umbod.core.telemetry.reporting import (
    UNKNOWN_PROVIDER,
    Filters,
    OwnerScope,
    Selection,
    Window,
)

_START = datetime(1970, 1, 1, tzinfo=UTC)
_WINDOW = Window(start=_START, end=_START + timedelta(seconds=1))
_OWNER = OwnerScope(owner_id="alice")


@pytest.fixture
def chat() -> Activity:
    evidence = Evidence(
        "alice",
        "instance",
        Harness("fourth", "Fourth", "desktop", "1"),
        "receipt",
        0,
        2_000_000_000,
        "",
        "",
    )
    fact = Fact(
        Kind.CHAT,
        Outcome.SUCCESS,
        (
            ("gen_ai.conversation.id", "session"),
            ("gen_ai.agent.id", "worker"),
            ("gen_ai.request.model", "requested"),
            ("gen_ai.response.model", "actual"),
        ),
        standard_usage({}),
    )
    return Activity(
        "opaque", evidence, 0, "start", UNAVAILABLE, UNAVAILABLE, "v1", fact
    )


@pytest.mark.parametrize(
    "event_ns, matches",
    [(-1, False), (0, True), (999_999_999, True), (1_000_000_000, False)],
)
def test_selection_uses_half_open_event_time_not_receipt(
    chat: Activity,
    event_ns: int,
    matches: bool,
) -> None:
    selection = Selection(owner=_OWNER, window=_WINDOW, filters=Filters())
    assert selection.matches(replace(chat, event_ns=event_ns)) is matches


def test_window_normalizes_offsets_and_accepts_exactly_ninety_days() -> None:
    start = _START.astimezone(timezone(timedelta(hours=5)))
    window = Window(start=start, end=start + timedelta(days=90))
    assert window.start.tzinfo is UTC
    assert window.end == _START + timedelta(days=90)


@pytest.mark.parametrize(
    "end",
    [
        _START,
        _START - timedelta(seconds=1),
        _START + timedelta(days=90, microseconds=1),
        datetime(1970, 1, 2),
    ],
)
def test_invalid_window_rejected(end: datetime) -> None:
    with pytest.raises(ValueError, match="validation error"):
        Window(start=_START, end=end)


def test_other_owner_cannot_match_same_identifiers(chat: Activity) -> None:
    selection = Selection(
        owner=OwnerScope(owner_id="bob"), window=_WINDOW, filters=Filters()
    )
    assert not selection.matches(chat)


def test_shared_token_evidence_cannot_be_selected_as_personal_activity() -> None:
    with pytest.raises(ValueError, match="no personal scope"):
        OwnerScope(owner_id="unowned")


@pytest.mark.parametrize(
    "values",
    [
        {"all_owned": True},
        {"owner_id": "unowned", "all_owned": True},
        {"owner_id": " ", "all_owned": True},
        {"owner_id": "reader", "all_owned": "true"},
        {"owner_id": "reader", "all_owned": 1},
    ],
)
def test_all_owned_requires_valid_reader_and_explicit_boolean(values: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        OwnerScope.model_validate(values)


def test_blank_owner_rejected() -> None:
    with pytest.raises(ValueError, match="nonblank"):
        OwnerScope(owner_id=" ")


@pytest.mark.parametrize(
    "filters",
    [
        {"variant": "desktop"},
        {"model": "requested"},
        {"tool": " "},
        {"source": "obsolete"},
    ],
)
def test_invalid_filters_rejected(filters: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        Filters.model_validate(filters)


def test_exact_filters_match_one_fact_with_opaque_conversation_and_scoped_model(
    chat: Activity,
) -> None:
    conversation = chat.conversation_id
    assert isinstance(conversation, str)
    filters = Filters(
        harness="fourth",
        variant="desktop",
        agent="worker",
        provider=UNKNOWN_PROVIDER,
        model="requested",
        conversation_id=conversation,
        operation=Kind.CHAT,
        outcome=Outcome.SUCCESS,
    )
    assert filters.matches(chat)
    assert not Filters(conversation_id="session").matches(chat)
    assert not Filters(provider=UNKNOWN_PROVIDER, model="actual").matches(chat)
    assert not Filters(provider="unknown", model="requested").matches(chat)
    assert not Filters(
        provider=UNKNOWN_PROVIDER, model="requested", tool="read"
    ).matches(chat)


def test_unknown_provider_does_not_match_unrelated_tools(chat: Activity) -> None:
    tool = replace(
        chat.fact, kind=Kind.EXECUTE_TOOL, dimensions=(("gen_ai.tool.name", "read"),)
    )
    assert not Filters(provider=UNKNOWN_PROVIDER).matches(replace(chat, fact=tool))
