from dataclasses import replace
from hashlib import sha256

from pydantic import TypeAdapter

from umbod.core.telemetry.genai import Activity, Disposition, Evidence, map_log
from umbod.core.telemetry.genai.correlation import operation_identity
from umbod.core.telemetry.normalization import NormalizedLogRecord, NormalizedRecord
from umbod.core.telemetry.normalization.mapping import text
from umbod.core.telemetry.normalization.models import ReportedInteger, TextValue

from .projection import _harness

_RECORD = TypeAdapter(NormalizedRecord)


def _mapping_input(record: NormalizedRecord) -> NormalizedLogRecord:
    if isinstance(record, NormalizedLogRecord):
        return record
    data = record.model_dump()
    data["schema_version"] = 2
    data["mapping"]["mapping_version"] = 2
    data["evidence"].update(schema_version=2, fields=())
    return NormalizedLogRecord.model_validate(data)


def _identity_attributes(record: NormalizedLogRecord) -> dict[str, object]:
    attributes: dict[str, object] = {}
    for item in record.evidence.correlations:
        if item.key in attributes:
            raise ValueError("Duplicate correlation key")
        attributes[item.key] = item.value.value if isinstance(item.value, TextValue) else item.value
    for field in record.evidence.fields:
        if field.key == "attempt":
            if field.key in attributes:
                raise ValueError("Duplicate attempt")
            attributes[field.key] = field.value.value if isinstance(field.value, ReportedInteger) else field.value
    return attributes


def normalized_activity(owner: str, payload: str, duplicate: int) -> Activity | Disposition:
    try:
        stored = _RECORD.validate_json(payload, strict=True)
        record = _mapping_input(stored)
        source = record.source
        evidence = Evidence(
            owner=owner,
            instance="",
            harness=_harness(text(source.service), text(source.service_version)),
            receipt_id=sha256(f"normalized:{duplicate}:{payload}".encode()).hexdigest(),
            position=0,
            receipt_ns=record.timestamps.receipt_ns,
            resource_schema_url=text(source.resource_schema_url),
            scope_schema_url=text(source.scope_schema_url),
        )
        attributes = _identity_attributes(record)
        mapped = map_log(evidence, record)
    except (ValueError, TypeError, OverflowError, RecursionError):
        return Disposition.FAILED
    if isinstance(mapped, Disposition):
        return mapped
    identity = operation_identity(mapped, attributes)
    dimensions = mapped.fact.dimensions
    if identity.ambiguous:
        dimensions += (("umbod.diagnostic", "ambiguous_identity"),)
    dimensions += (("umbod.outcome.authority", "explicit"),)
    return replace(
        mapped,
        id=evidence.scoped_id("owned", identity.operation_id),
        adapter_version=mapped.adapter_version if stored.schema_version == 2 else f"legacy:1:{mapped.adapter_version}",
        fact=replace(mapped.fact, dimensions=dimensions),
    )
