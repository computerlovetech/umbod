from uuid import uuid4

from umbod.core.connectors.portable.setup.schema import Closed, Saved, SetupRecord
from umbod.core.persistence import PydanticJsonCodec


def _legacy_record(state: dict[str, object]) -> SetupRecord:
    return PydanticJsonCodec(SetupRecord).decode({
        "target": {"connector_id": str(uuid4()), "revision_id": str(uuid4()), "target_id": "photos"},
        "fingerprint": "original", "expires_at": 1234, "state": state,
    })


def test_legacy_pending_record_is_invalidated_without_retaining_suggestions() -> None:
    record = _legacy_record({
        "kind": "pending", "generation": "initial", "configuration": {"team": "blue"},
        "proposal": {"origin": "https://photos.example", "authentication_type": "bearer"},
    })
    assert record.state == Closed(kind="closed", reason="configuration_changed")
    assert "blue" not in record.model_dump_json()


def test_legacy_saved_record_keeps_exact_binding_version() -> None:
    version = uuid4()
    record = _legacy_record({"kind": "saved", "version": str(version)})
    assert record.state == Saved(kind="saved", versions={"photos": version}, configuration_generation="initial")


def test_legacy_closed_record_keeps_reason() -> None:
    record = _legacy_record({"kind": "closed", "reason": "cancelled"})
    assert record.state == Closed(kind="closed", reason="cancelled")
