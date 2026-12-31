import ast
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest

from umbod.core.group_grants.schema import GRANT_TABLE
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE, CAPABILITY_REVISION_TABLE


ROOT = Path(__file__).parents[4] / "src" / "umbod"
CONSUMERS = (
    "core/permissions", "core/group_grants", "core/skills", "core/system_settings",
    "core/filesystem", "core/administrator/grants", "core/connectors",
    "core/tool_exposure.py", "core/administrator/connector_configuration/managed_permissions.py",
    "rest/mcp_permissions", "rest/skills", "rest/filesystem_administration", "rest/authentication/rest_middleware.py",
    "mcp/administrator/grants.py", "mcp/administrator/composition.py", "mcp/public_app.py",
    "mcp/connectors", "mcp/tools", "mcp/listeners/invocation_audit.py",
    "mcp/middleware/audit.py",
    "mcp/skills", "mcp/filesystem", "mcp/logging/audit", "mcp/auth", "mcp/authorization.py",
)
GROUP_INSTANCE_CHECKS = {
    "core/group_grants/contracts.py", "core/group_grants/sources.py",
    "core/permissions/stores/reads.py", "core/filesystem/stores/group_grants.py",
    "core/connectors/sdk/managed/revision_additions.py",
}


def _imports(node: ast.AST, package: str) -> tuple[str, ...]:
    if isinstance(node, ast.Import):
        return tuple(alias.name for alias in node.names)
    if isinstance(node, ast.ImportFrom):
        module = resolve_name("." * node.level + (node.module or ""), package)
        return tuple(f"{module}.{alias.name}" for alias in node.names)
    return ()


def _recipient_kind(expr: ast.AST, aliases: set[str]) -> bool:
    match expr:
        case ast.Name(id=name):
            return name in aliases
        case ast.Attribute(attr="target_kind"):
            return True
        case ast.Attribute(value=ast.Name(id=owner) | ast.Attribute(attr=owner), attr="kind"):
            return owner in {"target", "recipient", "registration", "adapter"}
        case _:
            return False


def _dispatch(node: ast.AST, names: set[str]) -> set[str]:
    if isinstance(node, ast.Compare):
        expressions = [node.left, *node.comparators]
    elif isinstance(node, ast.Match):
        expressions = [node.subject, *(case.pattern for case in node.cases)]
    else:
        return set()
    if not any(_recipient_kind(expr, names) for expr in expressions):
        return set()
    return {
        item.value for expr in expressions for item in ast.walk(expr)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    }


def _forbidden_imports(path: str) -> tuple[str, ...]:
    forbidden = ("umbod.core.agent_tokens", "umbod.rest.agent_tokens")
    if path != "core/group_grants/registry.py":
        forbidden += (
            "umbod.core.identity.agent_target", "umbod.core.groups.target",
            "umbod.core.group_grants.registry.AGENT_IDENTITY",
        )
    if path.startswith("mcp/logging/audit/"):
        forbidden += ("umbod.mcp.auth.agent_tokens.verified_managed_credential", "umbod.core.group_grants.authorization")
    if path != "core/group_grants/__init__.py":
        forbidden += ("umbod.core.group_grants.AgentGrantTarget", "umbod.core.group_grants.models.AgentGrantTarget")
    if path.startswith(("core/permissions/", "core/group_grants/")):
        forbidden += ("fastapi", "fastmcp", "mcp", "umbod.mcp", "umbod.rest")
    return forbidden


def _violations(path: str, source: str) -> list[str]:
    package = ".".join(("umbod", *Path(path).parent.parts))
    forbidden = _forbidden_imports(path)
    nodes = list(ast.walk(ast.parse(source, filename=path)))
    names = {"target_kind", "recipient_kind"}
    if path.startswith(("rest/mcp_permissions/", "mcp/logging/audit/")):
        names.add("kind")
    names.update(
        name.id for node in nodes if isinstance(node, ast.Assign) and _recipient_kind(node.value, names)
        for name in node.targets if isinstance(name, ast.Name)
    )
    violations: list[str] = []
    for node in nodes:
        for module in _imports(node, package):
            if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden):
                violations.append(f"{node.lineno}: imports {module}")
        for kind in _dispatch(node, names):
            if kind != "group" or path not in GROUP_INSTANCE_CHECKS:
                violations.append(f"{node.lineno}: dispatch on {kind}")
        if path in {"core/group_grants/authorization.py", "mcp/auth/agent_tokens.py"}:
            continue
        match node:
            case ast.Attribute(value=ast.Name(id=owner) | ast.Attribute(attr=owner), attr=attr):
                if owner in {"adapter", "registration", "policy", "binding"} and attr in {
                    "verify", "bearer", "verifier_factory", "managed",
                }:
                    violations.append(f"{node.lineno}: depends on {attr}")
            case ast.Attribute(value=ast.Call(func=ast.Attribute(attr="adapter")), attr="verify"):
                violations.append(f"{node.lineno}: depends on verify")
            case ast.Call(func=ast.Attribute(attr="require"), keywords=keywords):
                if any(keyword.arg == "managed" for keyword in keywords):
                    violations.append(f"{node.lineno}: requires authentication for assignment")
    return violations


def test_permission_consumers_do_not_select_identity_implementations() -> None:
    violations: list[str] = []
    for scope in CONSUMERS:
        root = ROOT / scope
        assert root.exists(), scope
        for path in root.rglob("*.py") if root.is_dir() else (root,):
            relative = path.relative_to(ROOT).as_posix()
            violations.extend(f"{relative}:{issue}" for issue in _violations(relative, path.read_text()))
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize(("source", "issue"), [
    ("from ...agent_tokens import store as auth", "1: imports umbod.core.agent_tokens.store"),
    ("import umbod.core.agent_tokens as auth", "1: imports umbod.core.agent_tokens"),
    ("from umbod.core import agent_tokens as tokens", "1: imports umbod.core.agent_tokens"),
    ("from ...group_grants import AgentGrantTarget as recipient", "1: imports umbod.core.group_grants.AgentGrantTarget"),
    ("recipient.kind in {'robot'}", "1: dispatch on robot"),
    ("family = credential.target.kind\n'agent' == family", "2: dispatch on agent"),
    ("match row.target_kind:\n case 'device': pass", "1: dispatch on device"),
    ("registration.verify is not None", "1: depends on verify"),
    ("registry.adapter(target).verify", "1: depends on verify"),
    ("registry.require(target, domain, managed=True)", "1: requires authentication for assignment"),
])
def test_dependency_regressions_are_detected(source: str, issue: str) -> None:
    assert _violations("core/permissions/stores/reads.py", source) == [issue]


def test_audit_receives_attribution_instead_of_credentials() -> None:
    path = "mcp/logging/audit/identity.py"
    assert _violations(path, "from ...auth.agent_tokens import verified_managed_credential as read") == [
        "1: imports umbod.mcp.auth.agent_tokens.verified_managed_credential"
    ]
    assert _violations(path, "from ...auth.agent_tokens import verified_managed_attribution as read") == []


def test_group_instance_reads_and_non_recipient_discriminators_remain_valid() -> None:
    assert _violations("core/permissions/stores/reads.py", """
from ...groups.models import GroupInstance
row.target_kind != "group"
target.kind == expected.kind
capability.kind == "tool"
caller.is_human and policy.administration == "replacement"
""") == []


def test_grant_and_revision_keys_isolate_equal_ids_of_different_kinds() -> None:
    for table in (GRANT_TABLE, CAPABILITY_PERMISSION_TABLE, CAPABILITY_REVISION_TABLE):
        assert {"target_kind", "target_id"} <= {field.name for field in table.key_codec.fields}, table.name


def test_public_permission_runtime_import_does_not_load_delivery_frameworks() -> None:
    program = (
        "from umbod.core.permissions import (ConnectorCapabilityPermission, ConnectorToolPermission, "
        "GroupConnectorToolPermissionState, InMemoryGroupConnectorToolPermissions); import sys; "
        "prefixes = ('fastmcp', 'mcp', 'umbod.mcp', 'umbod.rest'); "
        "loaded = [name for name in sys.modules "
        "if any(name == prefix or name.startswith(prefix + '.') for prefix in prefixes)]; "
        "raise SystemExit(','.join(loaded) if loaded else 0)"
    )
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
