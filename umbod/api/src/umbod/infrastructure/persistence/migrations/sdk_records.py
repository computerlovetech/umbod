import json
import re
from typing import Any

from umbod.core.administrator.action_reviews.schema import ReviewRow
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.system_settings.models import SystemSettings


_SCOPED = re.compile(r"(portable|sdk):([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})")
_BINDINGS = {
    "admin_delete_portable_target_binding:v1": ("admin_delete_sdk_target_binding:v1", "delete_sdk_target_binding"),
    "workspace_save_portable_bindings:v1": ("workspace_save_sdk_bindings:v1", "save_sdk_bindings"),
}
_REJECTIONS = {
    "portable_connector_not_found": "sdk_connector_not_found",
    "portable_binding_changed": "sdk_binding_changed",
}


def scoped_id(value: str) -> str:
    match = _SCOPED.fullmatch(value)
    if not match:
        return value
    if match[1] == "sdk":
        raise PersistenceStartupError("SDK migration: resolve conflicting reserved SDK identities before retrying")
    return "sdk:" + match[2]


def _move(fields: dict[str, Any], old: str, new: str) -> None:
    if old not in fields:
        return
    if new in fields:
        raise PersistenceStartupError("SDK migration: resolve conflicting connector settings before retrying")
    fields[new] = fields.pop(old)


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return fields


def upgrade_settings(value: str) -> str:
    settings = json.loads(value, object_pairs_hook=_object)
    original = json.dumps(settings, separators=(",", ":"))
    _move(settings, "portable_connectors_enabled", "sdk_connectors_enabled")
    exposure = settings.get("provider_exposure", {})
    _move(exposure, "internal:portable-authoring", "internal:sdk-authoring")
    for key in tuple(exposure):
        if key.startswith("connector:"):
            current = "connector:" + scoped_id(key.removeprefix("connector:"))
            if current != key:
                _move(exposure, key, current)
    SystemSettings.model_validate(settings)
    updated = json.dumps(settings, separators=(",", ":"))
    return value if updated == original else updated


def _reference(target: dict[str, Any]) -> None:
    old = target["connector_id"]
    current = scoped_id(old)
    if target["connector_kind"] != "portable" or current == old:
        raise ValueError("Inconsistent review reference")
    target.update(connector_id=current, connector_kind="sdk")


def _upgrade_binding(payload: dict[str, Any], purpose: str) -> None:
    review = payload["review"]
    new_purpose, operation = _BINDINGS[purpose]
    if review["operation"] != operation.replace("sdk", "portable"):
        raise ValueError("Inconsistent review purpose")
    payload["purpose"] = new_purpose
    review["operation"] = operation
    if review.get("rejection") in _REJECTIONS:
        review["rejection"] = _REJECTIONS[review["rejection"]]
    if operation == "delete_sdk_target_binding":
        _reference(review["target"]["connector"])
        if review["receipt"]:
            _reference(review["receipt"]["connector"])


def upgrade_review(row: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(row["payload"], object_pairs_hook=_object)
    purpose = payload["purpose"]
    review = payload["review"]
    if purpose in _BINDINGS:
        _upgrade_binding(payload, purpose)
    elif purpose == "admin_delete_connector:v1" and payload["target"]["connector_kind"] == "portable":
        _reference(payload["target"])
        _reference(review["target"])
        if review["receipt"]:
            _reference(review["receipt"]["connector"])
        row["target_key"] = scoped_id(row["target_key"])
    else:
        return row
    if review["status"] == "pending":
        row["expires_at"] = 0
        review["expires_at"] = "1970-01-01T00:00:00Z"
    ReviewRow.model_validate({**row, "payload": payload})
    return {**row, "payload": json.dumps(payload, separators=(",", ":"))}
