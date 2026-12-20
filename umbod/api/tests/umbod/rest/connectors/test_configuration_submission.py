from typing import Never

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from umbod.core.connectors.configuration_submission import ConfigurationInvalid, ConfigurationUnavailable
from umbod.core.connectors.native.validation import FreshCredentialsRequired
from umbod.rest.connectors.configuration import router
from umbod.rest.connectors.configuration_dependencies import get_configuration_writer


@pytest.mark.parametrize(
    "failure, status, code",
    [
        (ConfigurationInvalid, 422, "configuration_invalid"),
        (FreshCredentialsRequired, 422, "fresh_credentials_required"),
        (ConfigurationUnavailable, 503, "configuration_unavailable"),
    ],
)
def test_configuration_submission_reports_only_safe_recovery_codes(
    failure: type[Exception], status: int, code: str,
) -> None:
    async def reject() -> Never:
        raise failure() from RuntimeError("sensitive diagnostic")

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_configuration_writer] = reject

    with TestClient(app) as client:
        response = client.put("/connectors/native/example/configuration", json={"configuration": {}})

    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}
