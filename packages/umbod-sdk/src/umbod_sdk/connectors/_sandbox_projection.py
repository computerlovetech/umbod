from typing import Any


def tool_options(function: object, options: dict[str, Any]) -> dict[str, Any]:
    if isinstance(options.get("parameters"), dict):
        return {**options, "parameters": dict(options["parameters"])}
    return options


class UploadedFile:
    def __init__(self, filename: str, media_type: str, data: bytes) -> None:
        self.filename = filename
        self.media_type = media_type
        self.size = len(data)
        self._data = data

    def read(self) -> bytes:
        return self._data


def export_manifest(connector: Any, manifest: dict[str, Any]) -> dict[str, Any]:
    if type(connector._check) is not type(export_manifest):
        raise ValueError("invalid configuration check handler")
    for kind, capabilities in (("tool", connector._tools), ("prompt", connector._prompts), ("resource", connector._resources)):
        for capability in capabilities:
            if type(capability.function) is not type(export_manifest):
                raise ValueError(f"invalid {kind} handler")
    return manifest
