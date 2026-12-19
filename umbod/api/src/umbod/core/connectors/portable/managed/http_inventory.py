from collections.abc import Mapping
from dataclasses import dataclass
from operator import not_
from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator
from umbod_sdk.connectors.api.http_headers import validate_token_header_name, validate_token_slot
from umbod_sdk.connectors.api.http_operations import MAX_TOKEN_SLOTS, token_headers_by_target
from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.declaration import normalize_oauth_scopes

from umbod.proxies import Model

from ..contracts import PortableHttpTarget, PortableManifest
from ..draft_validation.models import ValidatedManifestSnapshot
from ..validation import http_operations_digest, json_snapshot
from .target_inventory import InventoryKind, TargetGroup

MAX_HTTP_TARGETS = 16


class ManagedHttpRequirement(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    authentication: Literal["unspecified", "none", "bearer", "oauth2"] = "unspecified"
    scopes: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, scopes: list[str]) -> list[str]:
        return normalize_oauth_scopes(scopes)

    @model_validator(mode="after")
    def check_scopes(self) -> Self:
        if self.scopes and self.authentication != "oauth2":
            raise ValueError("Scopes require OAuth2 authentication")
        return self


class ManagedHttpTargetDeclaration(ManagedHttpRequirement):
    token_headers: dict[str, str] = Field(default_factory=dict, max_length=16)
    target_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]

    @model_validator(mode="after")
    def check_token_headers(self) -> Self:
        if self.token_headers and self.authentication != "unspecified":
            raise ValueError("Token headers cannot be combined with explicit authentication")
        return self

    def manifest_entry(self) -> str | PortableHttpTarget:
        if self.authentication == "unspecified":
            return self.description
        entry: PortableHttpTarget = {"description": self.description, "authentication": self.authentication}
        if self.scopes:
            entry["scopes"] = list(self.scopes)
        return entry


def _token_headers(group: TargetGroup[ManagedHttpTargetDeclaration]) -> dict[str, dict[str, str]]:
    return {target.target_id: target.token_headers for target in group.declarations if target.token_headers}


@dataclass(frozen=True, slots=True)
class HttpCatalogEvidence:
    operations_digest: str
    token_headers: dict[str, dict[str, str]]
    requirements: dict[str, ManagedHttpRequirement]

    @classmethod
    def from_group(cls, group: TargetGroup[ManagedHttpTargetDeclaration]) -> Self:
        return cls(
            group.operations_digest,
            _token_headers(group),
            {
                target.target_id: ManagedHttpRequirement(authentication=target.authentication, scopes=target.scopes)
                for target in group.declarations if target.authentication != "unspecified"
            },
        )

    @property
    def key(self) -> InventoryKind[ManagedHttpTargetDeclaration]:
        return HTTP_INVENTORY

    def restore(self, descriptions: Mapping[str, str]) -> TargetGroup[ManagedHttpTargetDeclaration]:
        if (self.requirements.keys() | self.token_headers.keys()) - descriptions.keys():
            raise ValueError("Invalid stored HTTP targets")
        targets = tuple(self._http_target(key, description) for key, description in descriptions.items())
        return self.key.group(targets, self.operations_digest)

    def _http_target(self, target_id: str, description: str) -> ManagedHttpTargetDeclaration:
        requirement = self.requirements.get(target_id, ManagedHttpRequirement())
        return ManagedHttpTargetDeclaration(
            target_id=target_id, description=description, token_headers=self.token_headers.get(target_id, {}),
            authentication=requirement.authentication, scopes=requirement.scopes,
        )


def _project(manifest: ValidatedManifestSnapshot) -> TargetGroup[ManagedHttpTargetDeclaration]:
    headers = token_headers_by_target(manifest.http_operations)
    if len(manifest.http_targets) > MAX_HTTP_TARGETS or headers.keys() - manifest.http_targets.keys():
        raise ValueError("Invalid HTTP targets")
    targets = tuple(
        ManagedHttpTargetDeclaration(
            target_id=target_id, token_headers=headers.get(target_id, {}),
            **({"description": entry} if isinstance(entry, str) else entry),
        )
        for target_id, entry in manifest.http_targets.items()
    )
    return HTTP_INVENTORY.group(targets, http_operations_digest(manifest.http_operations))


def _matches(manifest: PortableManifest, group: TargetGroup[ManagedHttpTargetDeclaration]) -> bool:
    operations = manifest.get("http_operations", {})
    return (
        manifest["http_targets"] == {item.target_id: item.manifest_entry() for item in group.declarations}
        and token_headers_by_target(operations) == _token_headers(group)
        and http_operations_digest(operations) == group.operations_digest
    )


def _matches_candidate(manifest: PortableManifest, expected: ValidatedManifestSnapshot) -> bool:
    return manifest["http_targets"] == expected.http_targets and (
        json_snapshot(manifest.get("http_operations", {})) == json_snapshot(expected.http_operations)
    )


HTTP_INVENTORY = InventoryKind(HTTP_DECLARATIONS.kind, ManagedHttpTargetDeclaration, _project, _matches, _matches_candidate)


def _normalize_header_slots(value: object) -> object:
    headers = {"default": value} if isinstance(value, str) else value
    if not isinstance(headers, dict) or not 1 <= len(headers) <= MAX_TOKEN_SLOTS:
        raise ValueError("Invalid stored token mapping")
    names: set[str] = set()
    for slot, name in headers.items():
        validate_token_slot(slot)
        validate_token_header_name(name)
        if name.lower() in names:
            raise ValueError("Duplicate stored token header")
        names.add(name.lower())
    return headers


class HttpCatalogFields(Model):
    token_headers: dict[str, Annotated[dict[str, str], BeforeValidator(_normalize_header_slots)]] = Field(
        default_factory=dict, exclude_if=not_,
    )
    http_operations_sha256: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$", exclude_if=not_)
    http_requirements: dict[str, ManagedHttpRequirement] = Field(default_factory=dict, max_length=16, exclude_if=not_)


def encode_http_catalog(group: TargetGroup[ManagedHttpTargetDeclaration]) -> HttpCatalogFields:
    evidence = HttpCatalogEvidence.from_group(group)
    return HttpCatalogFields(
        http_operations_sha256=evidence.operations_digest, token_headers=evidence.token_headers,
        http_requirements=evidence.requirements,
    )


def decode_http_catalog(fields: HttpCatalogFields) -> HttpCatalogEvidence:
    return HttpCatalogEvidence(fields.http_operations_sha256, fields.token_headers, fields.http_requirements)
