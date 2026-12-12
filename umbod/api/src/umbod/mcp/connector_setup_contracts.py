from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, ConfigDict, Field, TypeAdapter

from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationType, PortableHttpOrigin
from umbod.core.connectors.portable.setup import AttentionReason
from umbod.mcp.administrator.operation_results import OperationResult
from umbod.proxies import Model


PREPARE_SETUP = "connector_prepare_setup"
GET_SETUP_STATUS = "connector_get_setup_status"
CONNECTOR_SETUP_TOOL_NAMES = frozenset({PREPARE_SETUP, GET_SETUP_STATUS})
TARGET_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
PRESENT_REVIEW_LINK = "Offer the user Umbod's returned review URL unchanged as Finish connector setup. Never ask for a token in chat."
RECOVER_PREPARE = (
    "If the prepare response is lost, call connector_get_setup_status with request.operation recover_setup using the original idempotency_key first. "
    "Retry only when that read confirms no record and less than 15 minutes have passed since the original attempt, "
    "with the same key and identical inputs. Never retry while the read outcome is unknown. "
    "After 15 minutes inspect the connector and ask before starting again with a fresh key."
)


class SetupContract(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SetupRequest[Command](SetupContract):
    request: Command


class PreparePortableHttp(SetupContract):
    operation: Literal["prepare_portable_http"] = Field(description="Request browser review of one unconfigured HTTP target on an unpublished portable connector.")
    connector_id: Annotated[UUID, Field(description="Managed connector UUID returned by portable_connector_submit_revision.")]
    expected_active_revision_id: Annotated[UUID, Field(description="Current active_revision_id reported on Local submission, not the revision_id in the historical submission receipt or the current draft head.")]
    target_id: Annotated[str, Field(pattern=TARGET_ID_PATTERN, description="Exact target ID from eligible_target_ids for the connector's current active revision.")]
    origin: Annotated[PortableHttpOrigin, Field(
        max_length=262,
        json_schema_extra={"pattern": r"^[Hh][Tt][Tt][Pp][Ss]://[A-Za-z0-9.-]{1,253}/?$"},
        description="Public HTTPS origin with a DNS hostname. No credentials, port, path, query, or fragment. A trailing slash and ASCII host case are normalized. DNS labels are checked by the server.",
    )]
    authentication_type: Annotated[PortableHttpAuthenticationType, Field(description="Use none for a public service or bearer to request an empty token field in the browser. Do not send a credential.")]
    idempotency_key: Annotated[UUID, Field(description="UUID generated once for this proposal. Keep it to reconcile a lost response; do not use it for different inputs.")]


class ReadSetup(SetupContract):
    operation: Literal["read_setup"] = Field(description="Read the current outcome after the user returns.")
    setup_id: Annotated[UUID, Field(description="Opaque setup UUID returned by a successful preparation. Omit idempotency_key.")]


class RecoverSetup(SetupContract):
    operation: Literal["recover_setup"] = Field(description="Look up an uncertain preparation before considering a retry.")
    idempotency_key: Annotated[UUID, Field(description="Original preparation UUID, useful after a lost response. Omit setup_id.")]


type PrepareSetupInput = PreparePortableHttp
type SetupStatusInput = Annotated[ReadSetup | RecoverSetup, Field(discriminator="operation")]


class SetupOutput(SetupContract):
    setup_id: UUID
    expires_at: AwareDatetime


class WaitingOutput(SetupOutput):
    status: Literal["waiting_for_user"]
    review_url: Annotated[str, Field(json_schema_extra={"format": "uri"}, description="Absolute Umbod workspace URL. Present it unchanged. It does not grant access.")]


class ReadyOutput(SetupOutput):
    status: Literal["ready"]


class AttentionOutput(SetupOutput):
    status: Literal["needs_attention"]
    reason: AttentionReason
    next_action: str


type SetupStatusOutput = WaitingOutput | ReadyOutput | AttentionOutput

PREPARE_INPUT = TypeAdapter(SetupRequest[PrepareSetupInput])
STATUS_INPUT = TypeAdapter(SetupRequest[SetupStatusInput])
PREPARE_OUTPUT = OperationResult[Literal["prepare_portable_http"], SetupStatusOutput]
STATUS_OUTPUT = OperationResult[Literal["read_setup", "recover_setup"], SetupStatusOutput]
