import pytest

from umbod.core.callers import GroupMembership
from umbod.core.callers.membership import select_group_membership


def test_explicit_selection_returns_only_selected_ids() -> None:
    current = GroupMembership(group_ids=("research", "admin", "private", "admin"))

    assert select_group_membership(current, {"admin", "research"}) == GroupMembership(
        group_ids=("admin", "research")
    )


@pytest.mark.parametrize("selection", [{"admin", "research"}, set()])
def test_missing_or_empty_selection_yields_no_membership(selection: set[str]) -> None:
    current = GroupMembership(group_ids=("admin", "private"))

    assert select_group_membership(current, selection) == GroupMembership(group_ids=())
