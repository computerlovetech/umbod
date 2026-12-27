from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic import JsonValue
from umbod_sdk.connectors.uploaded_file import UploadedFile

from umbod.core.connectors.sdk.ports import SdkSession
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.connectors.sdk.targets import SandboxBindings


class DocumentSandbox:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.sources: list[ConnectorSource] = []
        self.declaration: dict[str, Any] = {
            "manifest_version": 3,
            "connector_id": "documents",
            "display_name": "Documents",
            "description": "Check a document.",
            "capability_description": "This connector validates documents.",
            "configuration_schema": {
                "type": "object",
                "properties": {
                    "copies": {"type": "integer", "minimum": 1, "maximum": 3},
                    "ratio": {"type": "number"},
                    "enabled": {"type": "boolean"},
                    "region": {"type": "string"},
                },
                "required": ["copies"],
                "additionalProperties": False,
            },
            "configuration_check_handler_id": "configuration_check",
            "tools": [{
                "operation_name": "verify",
                "description": "Verify document.",
                "handler_id": "tool:verify",
                "upload": "document",
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            }],
            "prompts": [],
            "resources": [],
            "http_targets": {},
        }

    @asynccontextmanager
    async def open(self, source: ConnectorSource, bindings: SandboxBindings) -> AsyncIterator[SdkSession]:
        assert not bindings.kinds
        self.sources.append(source)
        yield self

    async def manifest(self) -> object:
        return self.declaration

    async def run(self, handler_id: str, arguments: dict[str, JsonValue]) -> object:
        pytest.fail("Upload must not use ordinary dispatch")

    async def run_configuration_check(self, handler_id: str, arguments: dict[str, JsonValue]) -> object:
        self.calls.append(handler_id)
        return {"valid": False, "message": None, "field_messages": {"copies": "Check the number of copies."}}

    async def run_upload(
        self, handler_id: str, arguments: dict[str, JsonValue], parameter: str, file: UploadedFile,
    ) -> object:
        self.calls.append(handler_id)
        assert arguments == {"configuration": {"copies": 1}}
        assert parameter == "document"
        return file.read().decode("ascii")


@pytest.fixture
def sandbox() -> DocumentSandbox:
    return DocumentSandbox()
