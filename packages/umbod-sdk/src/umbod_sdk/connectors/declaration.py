from __future__ import annotations

from typing import Any, Callable, Final

import umbod_sdk.connectors._projection as _projection
from umbod_sdk.connectors._check_result import ConfigurationCheckResult as ConfigurationCheckResult
from umbod_sdk.connectors._tool_result import ToolFailure as ToolFailure


UploadedFile = _projection.UploadedFile


_METADATA_FIELDS = ("id", "name", "description", "capability_description", "configuration")


class _Capability:
    def __init__(self, options: dict[str, Any], function: Callable[..., Any]) -> None:
        self.options = options
        self.function = function


class Connector:
    def __init__(
        self,
        *,
        id: str,
        name: str,
        description: str,
        capability_description: str,
        configuration: dict[str, Any],
        **options: _projection.Unpack[_projection.ConnectorOptions],
    ) -> None:
        if not isinstance(configuration, dict):
            raise ValueError("SDK connectors require an explicit JSON Schema configuration")
        self.id: Final[str] = id
        self.name: Final[str] = name
        self.description: Final[str] = description
        self.capability_description: Final[str] = capability_description
        self.configuration: Final[dict[str, Any]] = configuration
        self._connection_options: dict[str, str] = {}
        targets: dict[str, Any] = dict(options)
        if "connection_test" in targets:
            operation = targets.pop("connection_test")
            if not isinstance(operation, str) or not operation.strip():
                raise ValueError("connection_test requires an operation name")
            self._connection_options["connection_test"] = operation
        self._target_options = target_authoring().collect(targets)
        self._check: Callable[..., Any] | None = None
        self._tools: list[_Capability] = []
        self._prompts: list[_Capability] = []
        self._resources: list[_Capability] = []

    def __setattr__(self, name: str, value: object) -> None:
        if name in _METADATA_FIELDS and name in vars(self):
            raise AttributeError(f"Connector metadata '{name}' is read-only")
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        if name in _METADATA_FIELDS:
            raise AttributeError(f"Connector metadata '{name}' is read-only")
        object.__delattr__(self, name)

    def configuration_check(self, function: Callable[..., Any]) -> Callable[..., Any]:
        self._check = function
        return function

    def tool(self, *, description: str, **options: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        if not description:
            raise ValueError("tool requires a description")
        allowed = {"name", "parameters", "input_schema", "output_schema", "upload"}
        _validate_options("tool", options, allowed)
        for schema_key in ("input_schema", "output_schema"):
            if schema_key in options and not isinstance(options[schema_key], dict):
                raise TypeError(f"tool {schema_key} must be a JSON Schema object")

        def decorate(function: Callable[..., Any]) -> Callable[..., Any]:
            resolved = _projection.tool_options(function, options)
            if "name" in resolved and any(tool.options.get("name") == resolved["name"] for tool in self._tools):
                raise ValueError(f"connector '{self.id}' has duplicate tool operation name: {resolved['name']}")
            self._tools.append(_Capability({**resolved, "description": description}, function))
            return function

        return decorate

    def prompt(self, **options: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return _explicit_decorator("prompt", self._prompts, options)

    def resource(self, uri_template: str, **options: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        return _explicit_decorator("resource", self._resources, {**options, "uri_template": uri_template})

    def manifest(self) -> dict[str, Any]:
        if self._check is None:
            raise ValueError("connector requires a configuration check")
        if not (self._tools or self._prompts or self._resources):
            raise ValueError("SDK connector requires at least one tool, prompt or resource")
        extended = self._prompts or self._resources or self._connection_options or any(
            "upload" in tool.options for tool in self._tools
        )
        manifest: dict[str, Any] = {
            "manifest_version": 3 if extended else 2,
            **target_authoring().collect(self._target_options),
            "connector_id": self.id,
            "display_name": self.name,
            "description": self.description,
            "capability_description": self.capability_description.strip(),
            "configuration_schema": self.configuration,
            "configuration_check_handler_id": "configuration_check",
            "tools": [_tool_manifest(tool.options) for tool in self._tools],
        }
        if extended:
            manifest["prompts"] = _records("prompt", self._prompts)
            manifest["resources"] = _records("resource", self._resources)
            manifest.update(self._connection_options)
        return _projection.export_manifest(self, manifest)

    def _handler(self, handler_id: str) -> Callable[..., Any]:
        if handler_id == "configuration_check" and self._check is not None:
            return self._check
        for kind, capabilities in (("tool", self._tools), ("prompt", self._prompts), ("resource", self._resources)):
            for capability in capabilities:
                if handler_id == kind + ":" + capability.options["name"]:
                    return capability.function
        raise KeyError(handler_id)


def _snapshot(connector: Connector, tools: list[dict[str, Any]]) -> Connector:
    if type(connector) is not Connector:
        raise TypeError("Expected an SDK Connector")
    if type(connector._connection_options) is not dict or type(connector._target_options) is not dict:
        raise TypeError("Invalid connector options")
    _validate_options("connection", connector._connection_options, {"connection_test"})
    _validate_options("target", connector._target_options, set(target_authoring().fields))
    snapshot = Connector(
        id=connector.id,
        name=connector.name,
        description=connector.description,
        capability_description=connector.capability_description,
        configuration=connector.configuration,
        **{**connector._target_options, **connector._connection_options},
    )
    snapshot._check = connector._check
    if len(tools) != len(connector._tools):
        raise ValueError("Invalid tool count")
    for capabilities, register in (
        (connector._tools, snapshot.tool),
        (connector._prompts, snapshot.prompt),
        (connector._resources, snapshot.resource),
    ):
        if type(capabilities) is not list:
            raise TypeError("Expected SDK capability list")
        for capability in capabilities:
            if type(capability) is not _Capability or type(capability.options) is not dict:
                raise TypeError("Expected an SDK capability")
            options = tools[len(snapshot._tools)] if capabilities is connector._tools else capability.options
            register(**options)(capability.function)
    return snapshot


def _explicit_decorator(
    kind: str, capabilities: list[_Capability], options: dict[str, Any]
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    allowed = {"name", "description", "input_schema"}
    if kind == "resource":
        allowed.add("uri_template")
    _validate_options(kind, options, allowed)
    for field in ("name", "description"):
        if not isinstance(options.get(field), str) or not options[field].strip():
            raise ValueError(f"SDK {kind} requires a nonblank {field}")
    if not isinstance(options.get("input_schema"), dict):
        raise ValueError(f"SDK {kind} requires input_schema")

    def decorate(function: Callable[..., Any]) -> Callable[..., Any]:
        name = options["name"]
        if any(capability.options["name"] == name for capability in capabilities):
            raise ValueError(f"duplicate {kind} name: {name}")
        capabilities.append(_Capability(options, function))
        return function

    return decorate


def _records(kind: str, capabilities: list[_Capability]) -> list[dict[str, Any]]:
    return [
        {**capability.options, "handler_id": kind + ":" + capability.options["name"]}
        for capability in capabilities
    ]


def _tool_manifest(options: dict[str, Any]) -> dict[str, Any]:
    tool = {
        "operation_name": options["name"],
        "description": options["description"],
        "handler_id": "tool:" + options["name"],
    }
    if "upload" in options:
        tool["input_schema"] = {"type": "object", "properties": {}, "additionalProperties": False}
        tool["upload"] = options["upload"]
    else:
        tool["input_schema"] = options["input_schema"]
    if "output_schema" in options:
        tool["output_schema"] = options["output_schema"]
    return tool


def _validate_options(kind: str, options: dict[str, Any], allowed: set[str]) -> None:
    unknown = set(options) - allowed
    if unknown:
        option = sorted(unknown)[0]
        raise TypeError(f"{kind}() got an unexpected keyword argument '{option}'")


def normalize_oauth_scopes(value: object) -> list[str]:
    if not isinstance(value, list) or len(value) > 32:
        raise ValueError("HTTP target scopes must be a list of at most 32 strings")
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/-"
    for scope in value:
        if not isinstance(scope, str) or not 1 <= len(scope) <= 128 or any(c not in allowed for c in scope):
            raise ValueError("Invalid HTTP target OAuth scope")
    if len(set(value)) != len(value):
        raise ValueError("HTTP target scopes must be unique")
    return sorted(value)


def _normalize_http_target(value: object) -> str | dict[str, Any]:
    target = {"description": value} if isinstance(value, str) else value
    if not isinstance(target, dict) or set(target) - {"description", "authentication", "scopes"}:
        raise ValueError("Invalid HTTP target declaration")
    description = target.get("description")
    if not isinstance(description, str) or not description.strip() or len(description) > 256:
        raise ValueError("HTTP target description must be nonblank and at most 256 characters")
    authentication = target.get("authentication")
    if "scopes" in target and authentication != "oauth2":
        raise ValueError("HTTP target scopes require oauth2 authentication")
    if "authentication" not in target:
        return description.strip()
    if authentication not in ("none", "bearer", "oauth2"):
        raise ValueError("Invalid HTTP target authentication")
    declaration = {"description": description.strip(), "authentication": authentication}
    scopes = normalize_oauth_scopes(target.get("scopes", []))
    if scopes:
        declaration["scopes"] = scopes
    return declaration


def normalize_http_targets(value: object) -> dict[str, str | dict[str, Any]]:
    if not isinstance(value, dict) or len(value) > 16:
        raise ValueError("http_targets must be an object with at most 16 targets")
    targets: dict[str, str | dict[str, Any]] = {}
    for target_id, description in value.items():
        if not is_http_target_id(target_id):
            raise ValueError("HTTP target ID must match [a-z][a-z0-9_]{0,63}")
        targets[target_id] = _normalize_http_target(description)
    return targets


def is_http_target_id(value: object) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        return False
    letters = "abcdefghijklmnopqrstuvwxyz"
    allowed = letters + "0123456789_"
    return value[0] in letters and all(character in allowed for character in value)


def _http_operations(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise ValueError("http_operations must be a nonempty object")
    return dict(value)


class _TargetAuthoring:
    def __init__(
        self, kind: str, targets_field: str, operations_field: str, required: bool,
        normalize: Callable[[object], dict[str, Any]], operations: Callable[[object], object],
    ) -> None:
        self.kind = kind
        self.targets_field = targets_field
        self.operations_field = operations_field
        self.required = required
        self.normalize = normalize
        self.operations = operations

    def collect(self, options: dict[str, object]) -> dict[str, object]:
        fields: dict[str, object] = {}
        if self.required or self.targets_field in options:
            fields[self.targets_field] = self.normalize(options.get(self.targets_field, {}))
        if self.operations_field in options:
            fields[self.operations_field] = self.operations(options[self.operations_field])
        return fields


def target_fields(entries: tuple[tuple[str, str, str], ...]) -> tuple[str, ...]:
    fields = tuple(field for _, targets, operations in entries for field in (targets, operations))
    if len({kind for kind, _, _ in entries}) != len(entries):
        raise ValueError("Duplicate target declaration kind")
    if len(set(fields)) != len(fields):
        raise ValueError("Duplicate target declaration field")
    return fields


class _AuthoringRegistry:
    def __init__(self, *entries: _TargetAuthoring) -> None:
        self.entries = entries
        self.fields = target_fields(tuple((item.kind, item.targets_field, item.operations_field) for item in entries))

    def collect(self, options: dict[str, object]) -> dict[str, object]:
        _validate_options("Connector.__init__", options, set(self.fields))
        fields: dict[str, object] = {}
        for item in self.entries:
            fields.update(item.collect(options))
        return fields


def http_authoring() -> _TargetAuthoring:
    return _TargetAuthoring("http", "http_targets", "http_operations", True, normalize_http_targets, _http_operations)


def target_authoring() -> _AuthoringRegistry:
    return _AuthoringRegistry(http_authoring())
