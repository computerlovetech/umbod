from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from json import dumps
from typing import Literal

from .usage import UNAVAILABLE, Unavailable, Usage

GENAI_REVISION = "e07e65d27b66c4b4f65371b8e414961dad8e92f6"


class Kind(StrEnum):
    CREATE_AGENT = "create_agent"
    INVOKE_AGENT = "invoke_agent"
    INVOKE_WORKFLOW = "invoke_workflow"
    INVOKE_RUNNER = "invoke_runner"
    PLAN = "plan"
    CHAT = "chat"
    GENERATE_CONTENT = "generate_content"
    TEXT_COMPLETION = "text_completion"
    EMBEDDINGS = "embeddings"
    REALTIME_INFERENCE = "realtime_inference"
    FETCH_RESPONSE = "fetch_response"
    EXECUTE_TOOL = "execute_tool"
    PERMISSION = "umbod.permission"
    SKILL_ACTIVATION = "umbod.skill_activation"
    COST = "umbod.cost"
    USAGE = "umbod.usage"
    MODEL_REQUEST = "umbod.model_request"


class Outcome(StrEnum):
    SUCCESS = "success"
    ERROR = "error"
    UNKNOWN = "unknown"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class Disposition(StrEnum):
    UNMAPPED = "unmapped"
    NON_ACTIVITY = "non_activity"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Fact:
    kind: Kind
    outcome: Outcome
    dimensions: tuple[tuple[str, str], ...]
    usage: Usage

    @property
    def is_skill_load(self) -> bool:
        return (
            self.kind == Kind.EXECUTE_TOOL
            and self.outcome == Outcome.SUCCESS
            and ("umbod.tool.refinement", "load_skill") in self.dimensions
        )


@dataclass(frozen=True, slots=True)
class Harness:
    family: str
    display_name: str
    variant: str
    version: str


@dataclass(frozen=True, slots=True)
class Evidence:
    owner: str
    instance: str
    harness: Harness
    receipt_id: str
    position: int
    receipt_ns: int
    resource_schema_url: str
    scope_schema_url: str

    def scoped_id(self, namespace: str, *parts: str) -> str:
        fields = (self.owner, self.harness.family, self.instance, namespace, *parts)
        return sha256(dumps(fields, separators=(",", ":")).encode()).hexdigest()

    def __post_init__(self) -> None:
        required = (self.owner, self.harness.family, self.receipt_id)
        if (
            not all(value.strip() for value in required)
            or self.position < 0
            or self.receipt_ns <= 0
        ):
            raise ValueError("Invalid activity provenance")


@dataclass(frozen=True, slots=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str
    start_ns: int
    end_ns: int
    status: Literal["ok", "error", "unset"]
    attributes: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Activity:
    id: str
    evidence: Evidence
    event_ns: int
    time_basis: Literal["start", "event", "observed", "receipt"]
    end_ns: int | Unavailable
    duration_ns: int | Unavailable
    adapter_version: str
    fact: Fact

    @property
    def conversation_id(self) -> str | Unavailable:
        if not self.evidence.instance.strip():
            return UNAVAILABLE
        for key, value in self.fact.dimensions:
            if key == "gen_ai.conversation.id":
                return self.evidence.scoped_id("conversation", value)
        return UNAVAILABLE
