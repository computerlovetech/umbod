from asyncio import CancelledError

import pytest

from umbod.core.connectors.configuration_submission import (
    ConfigurationInvalid,
    ConfigurationUnavailable,
    submit_configuration,
)


@pytest.mark.asyncio
async def test_submission_commits_only_the_validated_payload_once() -> None:
    candidate, validated, receipt = object(), object(), object()
    calls: list[str] = []

    async def prepare() -> object:
        calls.append("prepare")
        return candidate

    async def validate(value: object) -> object:
        calls.append("validate")
        assert value is candidate
        return validated

    async def commit(value: object) -> object:
        calls.append("commit")
        assert value is validated
        return receipt

    result = await submit_configuration(prepare=prepare, validate=validate, commit=commit)

    assert result is receipt
    assert calls == ["prepare", "validate", "commit"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stage, failure, expected",
    [
        ("prepare", ConfigurationInvalid(), ["prepare"]),
        ("validate", ConfigurationInvalid(), ["prepare", "validate"]),
        ("validate", ConfigurationUnavailable(), ["prepare", "validate"]),
        ("validate", CancelledError(), ["prepare", "validate"]),
        ("commit", RuntimeError(), ["prepare", "validate", "commit"]),
    ],
)
async def test_submission_propagates_failure_without_retry_or_later_stages(
    stage: str, failure: BaseException, expected: list[str],
) -> None:
    calls: list[str] = []

    def record(name: str) -> None:
        calls.append(name)
        if name == stage:
            raise failure

    async def prepare() -> str:
        record("prepare")
        return "candidate"

    async def validate(candidate: str) -> str:
        record("validate")
        return candidate

    async def commit(validated: str) -> str:
        record("commit")
        return validated

    with pytest.raises(type(failure)) as caught:
        await submit_configuration(prepare=prepare, validate=validate, commit=commit)

    assert caught.value is failure
    assert calls == expected
