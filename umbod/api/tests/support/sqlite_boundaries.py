from __future__ import annotations

import ast
from pathlib import PurePosixPath
from textwrap import dedent
from typing import NamedTuple, Optional


class BoundaryViolation(NamedTuple):
    path: str
    line: int
    reason: str


PHYSICAL_FILES = frozenset({
    "persistence_runtime.py",
    "support/persistence_processes.py",
    "umbod/hosting/integration/test_api_server_process.py",
})
IMPORT_ONLY_FILE = "umbod/core/persistence/test_driver_package_imports.py"
PHYSICAL_FIXTURES = frozenset({
    "prepared_connector_store_database", "isolated_connector_store_database",
})


def qualified_name(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return f"{qualified_name(node.value, aliases)}.{node.attr}"
    return ""


def literal(node: Optional[ast.AST]) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    return None


def dictionary(node: ast.AST) -> dict[str, ast.AST]:
    if not isinstance(node, ast.Dict):
        return {}
    return {
        str(literal(key)): value
        for key, value in zip(node.keys, node.values, strict=True)
        if isinstance(literal(key), str)
    }


def backend_name(name: str) -> bool:
    parts = name.lower().split(".")
    return any(part in {"sqlite", "sqlite3", "aiosqlite"} for part in parts)


def backend_factory(name: str) -> bool:
    tail = name.rsplit(".", 1)[-1].lower()
    return (
        ("sqlite" in tail and tail.startswith(("create_", "prepared_", "prepare_")))
        or (tail.startswith("sqlite") and tail.endswith(("database", "connection", "driver")))
        or (backend_name(name) and tail in {"connect", "connection", "database"})
    )


def registry_name(name: str) -> bool:
    return (
        name == "DATABASE_ADAPTERS"
        or name.endswith(".DATABASE_ADAPTERS")
        or name.startswith("tests.umbod.infrastructure.persistence.adapters")
        or name.startswith("umbod.infrastructure.persistence.adapters")
    )


def environment_reason(key: object, value: object) -> str:
    if not isinstance(key, str):
        return ""
    normalized = key.upper()
    if normalized.startswith("UMBOD_") and "SQLITE" in normalized and "PATH" in normalized:
        return "SQLite path environment"
    if normalized == "UMBOD_CONNECTOR_STORE" and str(value).lower() == "sqlite":
        return "SQLite connector environment"
    if normalized == "UMBOD_TELEMETRY_ANALYTICS_ENABLED" and str(value).lower() in {"true", "1"}:
        return "SQLite analytics environment"
    return ""


def configuration_reason(node: ast.Call, name: str) -> str:
    tail = name.rsplit(".", 1)[-1]
    keywords = {item.arg: item.value for item in node.keywords if item.arg is not None}
    if tail in {"model_validate", "model_construct", "model_copy"}:
        tail = name.rsplit(".", 2)[-2]
        payload = node.args[0] if node.args else keywords.get("update", keywords.get("obj"))
        if payload is not None:
            keywords.update(dictionary(payload))
    reason = fields_reason(keywords)
    if reason:
        return reason
    if tail.lower() == "sqliteconnectorstoreconfig":
        return "SQLite connector configuration"
    if "config" in name.lower() and "sqlite_path" in keywords:
        return "SQLite path configuration"
    if tail == "ConnectorStoreConfig" and str(literal(keywords.get("type"))).lower() == "sqlite":
        return "SQLite connector configuration"
    if tail in {"TelemetryAnalyticsConfig", "telemetry_analytics"} and literal(keywords.get("enabled")) in (True, 1):
        return "SQLite analytics configuration"
    return ""


def configuration_assignment_reason(target: ast.Attribute, value: ast.AST, aliases: dict[str, str]) -> str:
    owner = qualified_name(target.value, aliases).rsplit(".", 1)[-1]
    if target.attr == "enabled" and owner in {"TelemetryAnalyticsConfig", "telemetry_analytics"}:
        if literal(value) in (True, 1):
            return "SQLite analytics configuration mutation"
    if target.attr == "type" and owner in {"ConnectorStoreConfig", "connector_store"}:
        if str(literal(value)).lower() == "sqlite":
            return "SQLite connector configuration mutation"
    return ""


def fields_reason(fields: dict[str, ast.AST]) -> str:
    for key, value in fields.items():
        reason = environment_reason(key, literal(value))
        if reason:
            return reason
    connector = fields.get("connector_store")
    if connector is not None and str(literal(dictionary(connector).get("type"))).lower() == "sqlite":
        return "SQLite connector configuration payload"
    telemetry = fields.get("telemetry")
    analytics = fields.get("telemetry_analytics", fields.get("analytics"))
    if telemetry is not None:
        analytics = dictionary(telemetry).get("analytics", analytics)
    if analytics is not None and literal(dictionary(analytics).get("enabled")) in (True, 1):
        return "SQLite analytics configuration payload"
    return ""


_SCAN_NODE_TYPES = (
    ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign, ast.Call, ast.Dict,
    ast.Attribute, ast.FunctionDef, ast.AsyncFunctionDef,
)


class _ScanNodes(NamedTuple):
    imports: list[ast.Import | ast.ImportFrom]
    assignments: list[ast.Assign | ast.AnnAssign]
    ordered: list[ast.AST]


def _scan_nodes(tree: ast.Module) -> _ScanNodes:
    nodes = _ScanNodes(imports=[], assignments=[], ordered=[])
    for node in ast.walk(tree):
        if not isinstance(node, _SCAN_NODE_TYPES):
            continue
        nodes.ordered.append(node)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            nodes.imports.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            nodes.assignments.append(node)
    return nodes


def embedded_programs(nodes: _ScanNodes, aliases: dict[str, str]) -> list[ast.AST]:
    programs: list[ast.AST] = []
    assigned = {
        target.id: node.value
        for node in nodes.assignments
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    for node in nodes.ordered:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id in {"program", "script", "code", "python_code"} for target in targets):
                if node.value is not None:
                    programs.append(node.value)
        if isinstance(node, ast.Call) and qualified_name(node.func, aliases).startswith("subprocess."):
            for argument in node.args:
                if isinstance(argument, (ast.List, ast.Tuple)):
                    for index, item in enumerate(argument.elts[:-1]):
                        if literal(item) == "-c":
                            candidate = argument.elts[index + 1]
                            if isinstance(candidate, ast.Name):
                                candidate = assigned.get(candidate.id, candidate)
                            programs.append(candidate)
    return programs


def source_text(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "embedded_value" for part in node.values)
    if isinstance(node, ast.Call):
        wrapper = qualified_name(node.func, aliases).rsplit(".", 1)[-1]
        if wrapper == "dedent" and node.args:
            return source_text(node.args[0], aliases)
        if wrapper == "strip" and isinstance(node.func, ast.Attribute):
            return source_text(node.func.value, aliases)
    return ""


def import_aliases(nodes: _ScanNodes) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in nodes.imports:
        if isinstance(node, ast.Import):
            for item in node.names:
                aliases[item.asname or item.name.split(".")[0]] = item.name if item.asname else item.name.split(".")[0]
        else:
            for item in node.names:
                aliases[item.asname or item.name] = f"{node.module or ''}.{item.name}"
    for node in nodes.assignments:
        if node.value is None:
            continue
        name = _assignment_alias(node.value, aliases)
        if name:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    aliases[target.id] = name
    return aliases


def _assignment_alias(value: ast.expr, aliases: dict[str, str]) -> str:
    if not isinstance(value, ast.Call):
        return qualified_name(value, aliases)
    constructor = qualified_name(value.func, aliases)
    tail = constructor.rsplit(".", 1)[-1]
    if tail.endswith("Config"):
        return constructor
    if tail in {"model_validate", "model_construct", "model_copy"}:
        return constructor.rsplit(".", 1)[0]
    return ""


def _import_reasons(node: ast.Import | ast.ImportFrom, imports_allowed: bool) -> list[str]:
    imported = (
        [item.name for item in node.names]
        if isinstance(node, ast.Import)
        else [f"{node.module or ''}.{item.name}" for item in node.names]
    )
    reasons: list[str] = []
    for name in imported:
        if registry_name(name):
            reasons.append("physical database adapter registry import")
        if not imports_allowed and (backend_name(name) or backend_factory(name)):
            reasons.append("SQLite backend import")
    return reasons


def _environment_call_reason(node: ast.Call, name: str, aliases: dict[str, str]) -> str:
    arguments = node.args
    if name.endswith(".setitem") and arguments and qualified_name(arguments[0], aliases) == "os.environ":
        arguments = arguments[1:]
    if name.endswith((".setenv", ".setitem")) and len(arguments) >= 2:
        return environment_reason(literal(arguments[0]), literal(arguments[1]))
    return ""


def _call_reasons(node: ast.Call, aliases: dict[str, str], config_allowed: bool, imports_allowed: bool) -> list[str]:
    name = qualified_name(node.func, aliases)
    reasons: list[str] = []
    if backend_factory(name):
        reasons.append("SQLite database factory or connection")
    if config_allowed and name.rsplit(".", 1)[-1] in {
        "create_configured_analytics_runtime", "ConfiguredPersistenceRuntimeProvider",
    }:
        reasons.append("configuration policy must not construct persistence runtimes")
    if registry_name(name):
        reasons.append("physical database adapter registry call")
    if not imports_allowed and (name.endswith("import_module") or name == "__import__"):
        if node.args and backend_name(str(literal(node.args[0]))):
            reasons.append("SQLite dynamic backend import")
    if not config_allowed:
        configuration = configuration_reason(node, name)
        if configuration:
            reasons.append(configuration)
        environment = _environment_call_reason(node, name, aliases)
        if environment:
            reasons.append(environment)
    return reasons


def _assignment_reasons(node: ast.Assign, aliases: dict[str, str]) -> list[str]:
    reasons: list[str] = []
    for target in node.targets:
        if isinstance(target, ast.Attribute):
            reason = configuration_assignment_reason(target, node.value, aliases)
            if reason:
                reasons.append(reason)
        if isinstance(target, ast.Subscript) and qualified_name(target.value, aliases) == "os.environ":
            reason = environment_reason(literal(target.slice), literal(node.value))
            if reason:
                reasons.append(reason)
    return reasons


def node_reasons(node: ast.AST, aliases: dict[str, str], config_allowed: bool, imports_allowed: bool) -> list[str]:
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return _import_reasons(node, imports_allowed)
    if isinstance(node, ast.Call):
        return _call_reasons(node, aliases, config_allowed, imports_allowed)
    if config_allowed:
        return []
    if isinstance(node, ast.Dict):
        reason = fields_reason(dictionary(node))
        return [reason] if reason else []
    if isinstance(node, ast.Assign):
        return _assignment_reasons(node, aliases)
    if isinstance(node, ast.Attribute) and node.attr == "sqlite_path":
        return ["SQLite configuration path reference"]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        if any(argument.arg in PHYSICAL_FIXTURES for argument in arguments):
            return ["physical connector database fixture"]
    return []


def scan_sqlite_boundaries(source: str, relative_path: str) -> tuple[BoundaryViolation, ...]:
    path = PurePosixPath(relative_path).as_posix()
    if path.startswith("tests/"):
        path = path[len("tests/"):]
    if path in PHYSICAL_FILES or path.startswith("umbod/infrastructure/"):
        return ()
    nodes = _scan_nodes(ast.parse(source, filename=path))
    aliases = import_aliases(nodes)
    config_allowed = path.startswith("umbod/config/")
    imports_allowed = path == IMPORT_ONLY_FILE
    violations = [
        BoundaryViolation(path, node.lineno, reason)
        for node in nodes.ordered
        for reason in node_reasons(node, aliases, config_allowed, imports_allowed)
    ]
    for program in embedded_programs(nodes, aliases):
        text = source_text(program, aliases)
        if not text:
            continue
        try:
            embedded = ast.parse(dedent(text))
        except (SyntaxError, ValueError):
            continue
        embedded_nodes = _scan_nodes(embedded)
        embedded_aliases = import_aliases(embedded_nodes)
        violations.extend(
            BoundaryViolation(path, program.lineno + node.lineno - 1, f"embedded Python: {reason}")
            for node in embedded_nodes.ordered
            for reason in node_reasons(node, embedded_aliases, config_allowed, imports_allowed)
        )
    return tuple(sorted(set(violations)))
