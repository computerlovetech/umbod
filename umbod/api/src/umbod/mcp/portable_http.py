from typing import Annotated, Literal, NotRequired, TypedDict

from pydantic import ConfigDict, Field

from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationType, PortableHttpOrigin
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY, MAX_HTTP_TARGETS, ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.http_revision import RevisionDependencies
from umbod.core.connectors.portable.managed.revision_review import PortableRevisionReviewReport
from umbod.core.connectors.portable.setup.inspection import PortableSetupSnapshot
from umbod.core.connectors.portable.setup.models import HttpTargetProposal as Proposal, HttpTargetReview
from umbod.proxies import Model


TARGET_ID_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
PREPARE = (
    "Use configuration.http_targets for up to 16 distinct targets with target_id, public HTTPS origin and authentication_type header_token for mapped targets, otherwise a compatible none, bearer or oauth2 provider. Leave OAuth endpoints and credentials for browser review. "
    "Use action configure for eligible_target_ids (default), or replace only for explicitly requested changes to replaceable_target_ids. "
    "Omitted settings and bindings are preserved. Omit http_targets for settings-only setup. "
)


class HttpSubmission(TypedDict):
    http_targets: NotRequired[tuple[ManagedHttpTargetDeclaration, ...]]
    eligible_target_ids: NotRequired[Annotated[list[Annotated[str, Field(pattern=TARGET_ID_PATTERN)]], Field(description="Declared, unconfigured targets on an unpublished connector. Omitted when there are no HTTP targets or current state cannot be read.")]]


class HttpTargetProposal(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    action: Literal["configure", "replace"] = Field(
        default="configure", description="Omit or use configure for an unbound target. Use replace only when explicitly changing a bound target. Bearer replacement requires a fresh token in the browser.",
    )
    target_id: Annotated[str, Field(pattern=TARGET_ID_PATTERN, description="Exact ID from eligible_target_ids for configure or replaceable_target_ids for replace.")]
    origin: Annotated[PortableHttpOrigin, Field(
        max_length=262,
        json_schema_extra={"pattern": r"^[Hh][Tt][Tt][Pp][Ss]://[A-Za-z0-9.-]{1,253}/?$"},
        description="Public HTTPS origin with a DNS hostname. No credentials, port, path, query, or fragment. A trailing slash and ASCII host case are normalized. DNS labels are checked by the server.",
    )]
    authentication_type: Annotated[PortableHttpAuthenticationType, Field(description="Use header_token for mapped headers. Otherwise use none for none, oauth2 for oauth2, bearer or oauth2 for bearer, and none, bearer or oauth2 for unspecified. Only administrators enter credentials and OAuth endpoints in the browser.")]


class HttpConfiguration(Model):
    http_targets: tuple[HttpTargetProposal, ...] = Field(
        default_factory=tuple, max_length=MAX_HTTP_TARGETS, description="Up to 16 distinct declared targets. Omit for settings-only review. Unlisted bindings are preserved.",
    )


def proposals(configuration: HttpConfiguration) -> tuple[Proposal, ...]:
    return tuple(
        Proposal(target.target_id, target.origin, target.authentication_type, target.action)
        for target in configuration.http_targets
    )


class HttpReviewFields(Model):
    http_targets: tuple[HttpTargetReview, ...]


class HttpInspection(Model):
    bound_target_ids: tuple[str, ...]
    missing_target_ids: tuple[str, ...]
    http_targets: tuple[ManagedHttpTargetDeclaration, ...]
    token_headers: dict[str, dict[str, str]]
    eligible_target_ids: tuple[str, ...]
    replaceable_target_ids: tuple[str, ...]


def inspect_targets(snapshot: PortableSetupSnapshot) -> HttpInspection:
    http = snapshot.for_kind(HTTP_INVENTORY)
    return HttpInspection(
        bound_target_ids=tuple(sorted(http.bound_target_ids)),
        missing_target_ids=http.missing_target_ids,
        http_targets=http.declarations,
        token_headers={target.target_id: target.token_headers for target in http.declarations if target.token_headers},
        eligible_target_ids=http.eligible_target_ids,
        replaceable_target_ids=http.replaceable_target_ids,
    )


def submission(result: HttpInspection, output: HttpSubmission) -> str:
    output["http_targets"] = result.http_targets
    output["eligible_target_ids"] = list(result.eligible_target_ids)
    targets = ", ".join(result.eligible_target_ids) or "none"
    return f"Eligible target IDs: {targets}. Use these current IDs to prepare HTTP setup."


class TargetChange(Model):
    target_id: str
    action: Literal["retain", "configure", "remove"]


class HttpComparison(Model):
    http_targets: tuple[TargetChange, ...]
    added_http_operations: tuple[str, ...]
    changed_http_operations: tuple[str, ...]
    removed_http_operations: tuple[str, ...]
    raw_http: bool


def compare(report: PortableRevisionReviewReport[RevisionDependencies]) -> HttpComparison:
    dependencies = report.dependencies
    if not isinstance(dependencies, RevisionDependencies):
        return HttpComparison(
            http_targets=(), added_http_operations=(), changed_http_operations=(), removed_http_operations=(), raw_http=False,
        )
    return HttpComparison(
        http_targets=tuple(TargetChange(target_id=item.target_id, action=item.action) for item in dependencies.targets),
        added_http_operations=tuple(item.name for item in dependencies.operations if item.before is None),
        changed_http_operations=tuple(item.name for item in dependencies.operations if item.before and item.after),
        removed_http_operations=tuple(item.name for item in dependencies.operations if item.after is None),
        raw_http=dependencies.raw_http,
    )
