import pytest
from pydantic import ValidationError
from pytest import MonkeyPatch

from umbod.config import OperatorSettings, build_app_config


def test_receiver_is_disabled_and_protected_by_default() -> None:
    config = build_app_config(OperatorSettings(_env_file=None))
    assert config.otlp_receiver.enabled is False
    assert config.otlp_receiver.allow_unauthenticated is False
    assert config.otlp_receiver.max_request_bytes == 10 * 1024 * 1024


def test_receiver_reads_operator_environment(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_OTLP_ENABLED", "true")
    monkeypatch.setenv("UMBOD_OTLP_MAX_REQUEST_BYTES", "4096")
    config = build_app_config(OperatorSettings(_env_file=None))
    assert config.otlp_receiver.enabled is True
    assert config.otlp_receiver.allow_unauthenticated is False
    assert config.otlp_receiver.max_request_bytes == 4096


def test_local_unauthenticated_ingestion_requires_explicit_opt_in() -> None:
    config = build_app_config(
        OperatorSettings(
            _env_file=None, otlp_enabled=True, otlp_allow_unauthenticated=True
        )
    )
    assert config.otlp_receiver.allow_unauthenticated is True


def test_production_rejects_unauthenticated_ingestion_before_oidc_validation() -> None:
    operator = OperatorSettings(
        _env_file=None,
        profile="production",
        auth="google",
        root_secret="production-root",
        otlp_allow_unauthenticated=True,
    )
    with pytest.raises(ValueError, match="only allowed with UMBOD_PROFILE=local"):
        build_app_config(operator)


@pytest.mark.parametrize("limit", [0, -1])
def test_request_size_limit_must_be_positive(limit: int) -> None:
    with pytest.raises(ValidationError):
        OperatorSettings(_env_file=None, otlp_max_request_bytes=limit)
