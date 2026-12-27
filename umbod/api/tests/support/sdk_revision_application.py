from collections.abc import Awaitable, Callable
from hashlib import sha256
from json import loads
from uuid import UUID

from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from tests.support.sdk_configuration import begin_saved_check, save_settings
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.connectors.sdk.contracts import SdkManifest, PreparedSdkConnector
from umbod.core.connectors.sdk.draft_validation import DraftValidationUnavailable, SdkDraftValidation, ValidationChecks, ValidationOutcome
from umbod.core.connectors.sdk.draft_validation.models import (
    AbsentOutputSchema,
    DeclaredOutputSchema,
    ValidatedManifestSnapshot,
    ValidatedPromptSnapshot,
    ValidatedResourceSnapshot,
    ValidatedSource,
    ValidatedToolSnapshot,
)
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts,
)
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.readiness_ports import SavedConfigurationGeneration
from umbod.core.connectors.sdk.managed.readiness_store import DatabaseManagedSdkReadinessStore
from umbod.core.connectors.sdk.managed.revision_application import SdkRevisionApplication
from umbod.core.connectors.sdk.managed.http_revision_store import HttpRevisionStrategy
from umbod.core.connectors.sdk.managed.revision_application_store import DatabaseRevisionApplicationStore
from umbod.core.connectors.sdk.managed.revision_inspection import SdkRevisionInspection
from umbod.core.connectors.sdk.managed.service import SdkConnectorSubmit
from umbod.core.connectors.sdk.managed.store import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.validation import json_snapshot
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database
from umbod.core.publishing.factories import create_connector_publishing_store

AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://example.test", "first"))
EDITOR = AdministratorDraftAuthor(DraftAuthor("https://example.test", "second"))
BASELINE_SOURCE = "active implementation"
CANDIDATE_SOURCE = "next implementation"
SAVED_VALUES = {"workspace": "unchanged"}


def _tool(name: str, *, updated: bool) -> ValidatedToolSnapshot:
    if updated:
        return ValidatedToolSnapshot(
            operation_name=name, handler_id=f"tool:{name}", upload="", description="Candidate tool",
            input_schema={"type": "object", "properties": {"recipient": {"type": "string"}}, "required": ["recipient"]},
            output_schema=DeclaredOutputSchema(state="declared", json_schema={"type": "string"}),
        )
    return ValidatedToolSnapshot(
        operation_name=name, handler_id=f"tool:{name}", upload="", description="Original tool", input_schema={"type": "object"},
        output_schema=AbsentOutputSchema(state="absent"),
    )


def _manifest(*, updated: bool) -> ValidatedManifestSnapshot:
    properties: dict[str, JsonValue] = {"workspace": {"type": "string"}}
    if updated:
        properties["language"] = {"type": "string"}
    return ValidatedManifestSnapshot(
        manifest_version=2, configuration_check_handler_id="configuration_check",
        http_targets={},
        connector_id="greeting",
        display_name="Candidate" if updated else "Original",
        description="Greets a visitor" if updated else "Greets the world",
        capability_description="Candidate capability" if updated else "Original capability",
        configuration_schema_json=json_snapshot({
            "type": "object", "additionalProperties": False, "properties": properties, "required": ["workspace"],
        }),
        tools=(_tool("greet", updated=updated), _tool("disabled", updated=False)),
    )


def mixed_revision(manifest: ValidatedManifestSnapshot) -> ValidatedManifestSnapshot:
    empty: dict[str, JsonValue] = {"type": "object", "properties": {}, "additionalProperties": False}
    prompt = ValidatedPromptSnapshot(name="greet", handler_id="prompt:greet", description="Greeting", input_schema=empty)
    overview = ValidatedResourceSnapshot(
        name="overview", handler_id="resource:overview", description="Overview", input_schema=empty,
        uri_template="docs://library",
    )
    item = ValidatedResourceSnapshot(
        name="item", handler_id="resource:item", description="Item", uri_template="docs://library/{item}",
        input_schema={
            "type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"], "additionalProperties": False,
        },
    )
    upload = ValidatedToolSnapshot(
        handler_id="tool:import_data", operation_name="import_data", description="Import data",
        input_schema=empty, upload="document", output_schema=AbsentOutputSchema(state="absent"),
    )
    return manifest.model_copy(update={
        "manifest_version": 3, "tools": (*manifest.tools, upload), "prompts": (prompt,), "resources": (overview, item),
    })


class RevisionTestRuntime:
    def __init__(self) -> None:
        self.profile_id = "current-profile"
        self.manifests = {BASELINE_SOURCE: _manifest(updated=False), CANDIDATE_SOURCE: _manifest(updated=True)}
        self.validation_overrides: dict[str, ValidationOutcome | DraftValidationUnavailable] = {}
        self.prepared: list[str] = []
        self.checked: list[dict[str, JsonValue]] = []
        self.check_result = ConnectorConfigurationCheckResult(valid=True)
        self.after_check: Callable[[], Awaitable[None]] = self._complete_check

    async def _complete_check(self) -> None:
        return

    async def validate(self, source: str) -> ValidationOutcome:
        if source in self.validation_overrides:
            override = self.validation_overrides[source]
            if isinstance(override, DraftValidationUnavailable):
                raise override
            return override
        return ValidatedSource(
            "valid", ValidationChecks("passed", "passed", "passed", "not_checked"), (), False, self.manifests[source],
        )

    async def prepare(self, source: str) -> PreparedSdkConnector:
        self.prepared.append(source)
        manifest = self.manifests[source]
        prepared: SdkManifest = {
            "manifest_version": manifest.manifest_version,
            "http_targets": manifest.http_targets,
            "connector_id": manifest.connector_id,
            "display_name": manifest.display_name,
            "description": manifest.description,
            "capability_description": manifest.capability_description,
            "configuration_schema": loads(manifest.configuration_schema_json),
            "configuration_check_handler_id": manifest.configuration_check_handler_id,
            "tools": [],
        }
        if manifest.manifest_version == 3:
            prepared["prompts"] = [prompt.model_dump() for prompt in manifest.prompts]
            prepared["resources"] = [resource.model_dump() for resource in manifest.resources]
        if manifest.connection_test:
            prepared["connection_test"] = manifest.connection_test
        if manifest.http_operations:
            prepared["http_operations"] = manifest.http_operations
        for tool in manifest.tools:
            prepared["tools"].append({
                "handler_id": tool.handler_id, "operation_name": tool.operation_name,
                "description": tool.description, "input_schema": tool.input_schema,
            })
            if tool.upload:
                prepared["tools"][-1]["upload"] = tool.upload
            if isinstance(tool.output_schema, DeclaredOutputSchema):
                prepared["tools"][-1]["output_schema"] = tool.output_schema.json_schema
        return PreparedSdkConnector(source, sha256(source.encode()).digest(), json_snapshot(prepared))

    async def check_configuration(
        self, connector: PreparedSdkConnector, configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        assert connector.source == CANDIDATE_SOURCE
        self.checked.append(configuration)
        await self.after_check()
        return self.check_result


class RevisionApplyScenario:
    def __init__(self, database: Database, runtime: RevisionTestRuntime) -> None:
        self.database = database
        self.runtime = runtime
        self.drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        self.validation = SdkDraftValidation(self.drafts, runtime, max_concurrent_validations=1)
        self.submission = SdkConnectorSubmit(
            self.drafts, lambda: self.validation, DatabaseManagedConnectorStore(database),
        )
        self.catalog = DatabaseManagedConnectorCatalogStore(database)
        self.readiness = DatabaseManagedSdkReadinessStore(database)
        self.http = DatabaseSdkHttpAuthenticationStore(
            database, AuthenticatedTextCipher("revision-tests"), bearer_encryption_available=True,
        )
        self.store = DatabaseRevisionApplicationStore(database, HttpRevisionStrategy(self.http))
        self.application = SdkRevisionApplication(
            self.store, SdkRevisionInspection(self.drafts, self.validation), runtime,
        )


async def prepare_apply_scenario(
    scenario: RevisionApplyScenario,
) -> tuple[ManagedConnectorReceipt, DraftReceipt, ApplySdkRevision]:
    original = await scenario.drafts.create(AUTHOR, BASELINE_SOURCE)
    receipt = await scenario.submission.submit(AUTHOR, original.draft_id, original.revision_id)
    assert isinstance(receipt, ManagedConnectorReceipt)
    connector_id = receipt.connector_id
    await save_settings(scenario.database, connector_id, SAVED_VALUES)
    await mark_configuration_ready(scenario.database, connector_id)
    publishing = await create_connector_publishing_store(scenario.database)
    await publishing.publish_connector(sdk_permission_id(connector_id))
    if any(tool.operation_name == "greet" for tool in scenario.runtime.manifests[BASELINE_SOURCE].tools):
        activation = await create_capability_activation_store(scenario.database)
        await activation.set_status(CapabilityRef("sdk", sdk_permission_id(connector_id), "tool", "greet"), ActivationStatus.ENABLED)
    candidate = await scenario.drafts.save_revision(EDITOR, original.draft_id, original.revision_id, CANDIDATE_SOURCE)
    assert isinstance(candidate, DraftReceipt)
    return receipt, original, ApplySdkRevision(connector_id, candidate.revision_id, original.revision_id)


async def mark_configuration_ready(database: Database, connector_id: UUID) -> None:
    readiness = DatabaseManagedSdkReadinessStore(database)
    saved = await begin_saved_check(database, connector_id)
    assert isinstance(saved, SavedConfigurationGeneration)
    assert await readiness.record_ready(connector_id, saved.generation)
