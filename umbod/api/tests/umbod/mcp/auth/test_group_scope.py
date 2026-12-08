import pytest
from pydantic import TypeAdapter, ValidationError

from umbod.mcp.auth.group_scope import McpGroupScope, SelectedMcpGroups

_SCOPE = TypeAdapter(McpGroupScope)


@pytest.mark.parametrize(
    "group_ids", [[], ["admin"], ["admin", "admin"], ["admin", ""], ["admin", 12]]
)
def test_signed_selected_scope_rejects_invalid_group_ids(group_ids: list[object]) -> None:
    with pytest.raises(ValidationError, match="group_ids"):
        _SCOPE.validate_python({"kind": "selected", "group_ids": group_ids})


def test_signed_selected_scope_canonicalizes_group_order() -> None:
    scope = _SCOPE.validate_json('{"kind":"selected","group_ids":["research","admin"]}')

    assert isinstance(scope, SelectedMcpGroups)
    assert scope.group_ids == ("admin", "research")
