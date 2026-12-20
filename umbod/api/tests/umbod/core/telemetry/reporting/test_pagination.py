from datetime import UTC, datetime, timedelta

import pytest

from umbod.core.telemetry.reporting import (
    Conversations,
    CursorSigner,
    Dimension,
    Filters,
    Groups,
    Operations,
    Order,
    OwnerScope,
    PageRequest,
    PageScope,
    Position,
    Selection,
    Snapshot,
    SnapshotExpired,
    Window,
)

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_OWNER = OwnerScope(owner_id="alice")
_WINDOW = Window(start=_NOW - timedelta(days=1), end=_NOW)
_SELECTION = Selection(owner=_OWNER, window=_WINDOW, filters=Filters())
_SNAPSHOT = Snapshot(
    id="snapshot", owner=_OWNER, generation="gen", watermark=4, as_of=_NOW
)
_POSITION = Position(sort_value=3, key="id")
_SIGNER = CursorSigner(b"x" * 32)


def _scope(resource: Operations | Conversations | Groups) -> PageScope:
    return PageScope(selection=_SELECTION, snapshot=_SNAPSHOT, resource=resource)


def test_cursor_continues_until_fifteen_minute_boundary() -> None:
    scope = _scope(Operations())
    cursor = _SIGNER.sign(scope, _POSITION)
    expires = _NOW + timedelta(minutes=15)
    assert (
        _SIGNER.verify(scope, cursor, expires - timedelta(microseconds=1)) == _POSITION
    )
    with pytest.raises(SnapshotExpired):
        _SIGNER.verify(scope, cursor, expires)


@pytest.mark.parametrize(
    "resource",
    [Operations(order=Order.ASC), Conversations(), Groups(group_by=Dimension.DAY)],
)
def test_cursor_bound_to_order_and_resource(
    resource: Operations | Conversations | Groups,
) -> None:
    cursor = _SIGNER.sign(_scope(Operations()), _POSITION)
    with pytest.raises(ValueError, match="Invalid cursor"):
        _SIGNER.verify(_scope(resource), cursor, _NOW)


def test_cursor_rejects_changed_search_filter_snapshot_or_signature() -> None:
    scope = _scope(Conversations())
    cursor = _SIGNER.sign(scope, _POSITION)
    changed = Selection(owner=_OWNER, window=_WINDOW, filters=Filters(harness="other"))
    for other in (
        _scope(Conversations(search="term")),
        PageScope(selection=changed, snapshot=_SNAPSHOT, resource=Conversations()),
        PageScope(
            selection=_SELECTION,
            snapshot=_SNAPSHOT.model_copy(update={"id": "other"}),
            resource=Conversations(),
        ),
    ):
        with pytest.raises(ValueError, match="Invalid cursor"):
            _SIGNER.verify(other, cursor, _NOW)
    with pytest.raises(ValueError, match="Invalid cursor"):
        CursorSigner(b"y" * 32).verify(scope, cursor, _NOW)


@pytest.mark.parametrize("other", [_OWNER, OwnerScope(owner_id="bob", all_owned=True)])
def test_admin_cursor_is_bound_to_scope_and_reader(other: OwnerScope) -> None:
    def scoped(owner: OwnerScope) -> PageScope:
        return PageScope(
            selection=_SELECTION.model_copy(update={"owner": owner}),
            snapshot=_SNAPSHOT.model_copy(update={"owner": owner}),
            resource=Operations(),
        )

    cursor = _SIGNER.sign(scoped(OwnerScope(owner_id="alice", all_owned=True)), _POSITION)
    with pytest.raises(ValueError, match="Invalid cursor"):
        _SIGNER.verify(scoped(other), cursor, _NOW)


def test_snapshot_cannot_be_used_by_another_owner() -> None:
    selection = Selection(
        owner=OwnerScope(owner_id="bob"), window=_WINDOW, filters=Filters()
    )
    with pytest.raises(ValueError, match="Snapshot owner mismatch"):
        PageScope(selection=selection, snapshot=_SNAPSHOT, resource=Operations())


@pytest.mark.parametrize(
    "resource, keys",
    [
        (Operations(), "abc"),
        (Conversations(), "abc"),
        (Groups(group_by=Dimension.HARNESS), "abc"),
        (Operations(order=Order.ASC), "cab"),
        (Groups(group_by=Dimension.DAY), "cab"),
    ],
)
def test_sort_direction_preserves_ascending_tie_breaks(
    resource: Operations | Conversations | Groups,
    keys: str,
) -> None:
    positions = [
        Position(sort_value=2, key="b"),
        Position(sort_value=1, key="c"),
        Position(sort_value=2, key="a"),
    ]
    assert (
        "".join(p.key for p in sorted(positions, key=_scope(resource).sort_key)) == keys
    )


def test_search_is_literal_case_insensitive_and_bounded() -> None:
    query = Conversations(search="%_A")
    assert query.matches("Ref%_a", "Other")
    assert query.matches("Ref", "Harness%_a")
    assert not query.matches("Ref1a", "Other")
    assert Conversations(search="a" * 128).matches("a" * 128, "")
    with pytest.raises(ValueError, match="search"):
        Conversations(search="a" * 129)


def test_page_limit_defaults_to_twenty_and_is_bounded() -> None:
    assert PageRequest().limit == 20
    assert PageRequest(limit=1).limit == 1
    assert PageRequest(limit=100).limit == 100
    for limit in (0, 101):
        with pytest.raises(ValueError, match="limit"):
            PageRequest(limit=limit)
