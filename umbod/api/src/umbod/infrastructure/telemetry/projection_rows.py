from collections.abc import Iterator, Mapping
from hashlib import sha256
from json import loads
from typing import Any

from pydantic import TypeAdapter

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import OwnedLog, UnownedLog
from umbod.core.telemetry.genai import Activity, Disposition, Evidence
from umbod.core.telemetry.genai.metrics import MetricPoint
from umbod.core.telemetry.genai.reconciliation import reconcile
from umbod.core.telemetry.processing import Projection, Receipt

from .values import from_microseconds, to_microseconds

LEASE_US = 60_000_000
CANDIDATE_LIMIT = 8
_ACTIVITY = TypeAdapter(Activity)
_EVIDENCE = TypeAdapter(Evidence)
_METRIC = TypeAdapter(MetricPoint)


def receipt_from_row(row: Mapping[str, Any]) -> Receipt:
    owner = row["owner_id"]
    receipt = Receipt(
        id=row["id"],
        signal=TelemetrySignal(row["signal"]),
        encoding=row["encoding"],
        raw_payload=row["raw_payload"],
        owner=UnownedLog(kind="unowned") if owner is None else OwnedLog(kind="owned", owner_id=owner),
        received_at=from_microseconds(row["received_at_us"]),
    )
    digest = row["payload_sha256"]
    if digest is not None and sha256(receipt.raw_payload).hexdigest() != digest:
        raise ValueError("Invalid archive digest")
    return receipt


def receipt_owner_id(receipt: Receipt) -> str | None:
    return receipt.owner.owner_id if isinstance(receipt.owner, OwnedLog) else None


def _validate_evidence(receipt: Receipt, projections: tuple[Projection, ...]) -> None:
    owner = receipt_owner_id(receipt) or "unowned"
    for item in projections:
        if isinstance(item.result, MetricPoint) and receipt.signal != TelemetrySignal.METRICS:
            raise ValueError("Invalid metric provenance")
        if isinstance(item.result, (Activity, MetricPoint)):
            evidence = item.result.evidence
            if (evidence.owner, evidence.receipt_id, evidence.position) != (owner, str(receipt.id), item.position):
                raise ValueError("Invalid activity provenance")


def _serialize(activity: Activity) -> str:
    return _ACTIVITY.dump_json(activity, exclude={"evidence"}).decode()


def fact_rows(receipt: Receipt, projections: tuple[Projection, ...]) -> list[tuple[str, str]]:
    _validate_evidence(receipt, projections)
    facts: dict[str, Activity] = {}
    for item in projections:
        current = item.result
        if isinstance(current, Activity):
            previous = facts.get(current.id)
            facts[current.id] = current if previous is None else reconcile(previous, current)
    return [(key, _serialize(facts[key])) for key in sorted(facts)]


def revised_facts(
    projections: tuple[Projection, ...], facts: list[tuple[str, str]], existing: Mapping[str, str],
) -> Iterator[tuple[str, str]]:
    evidence = {item.result.id: item.result.evidence for item in projections if isinstance(item.result, Activity)}
    for key, incoming in facts:
        stored = existing[key]
        if stored != incoming:
            previous = _ACTIVITY.validate_python({**loads(stored), "evidence": evidence[key]})
            current = _ACTIVITY.validate_python({**loads(incoming), "evidence": evidence[key]})
            merged = _serialize(reconcile(previous, current))
            if stored != merged:
                yield merged, key


def metric_rows(
    receipt: Receipt, projections: tuple[Projection, ...],
) -> Iterator[tuple[int | str | None, ...]]:
    for item in projections:
        if isinstance(item.result, MetricPoint):
            yield (
                receipt.id, item.position, item.resource_index, item.scope_index,
                item.record_index, item.point_index, receipt_owner_id(receipt), to_microseconds(receipt.received_at),
                item.result.stream.id, _METRIC.dump_json(item.result).decode(),
            )


def evidence_rows(
    receipt: Receipt, projections: tuple[Projection, ...],
) -> Iterator[tuple[int | str | None, ...]]:
    owner_id = receipt_owner_id(receipt)
    received_at_us = to_microseconds(receipt.received_at)
    for item in projections:
        if isinstance(item.result, MetricPoint):
            continue
        yield (
            receipt.id, item.position, item.resource_index, item.scope_index,
            item.record_index, item.point_index, receipt.signal.value, owner_id, received_at_us,
            item.result.id if isinstance(item.result, Activity) else None,
            _EVIDENCE.dump_json(item.result.evidence).decode() if isinstance(item.result, Activity) else None,
            item.result.value if isinstance(item.result, Disposition) else None,
        )
