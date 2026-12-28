from unittest.mock import Mock
from uuid import uuid4

import pytest
from starlette.requests import Request

from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DraftAuthor
from umbod.core.persistence import Database
from umbod.rest.connectors.sdk.dependencies import DeferredSdkRevisionInspection
from umbod.sdk_runtime import AdminSdkRuntime


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_type", [ValueError, RuntimeError])
async def test_revision_inspection_propagates_unexpected_validator_defect(failure_type: type[Exception]) -> None:
    runtime = Mock(spec=AdminSdkRuntime)
    failure = failure_type("unexpected validator construction defect")
    runtime.draft_validator.side_effect = failure
    request = Request({"type": "http", "state": {"admin_sdk_runtime": runtime}})
    inspection = DeferredSdkRevisionInspection(Mock(spec=Database), request, Mock())
    author = AdministratorDraftAuthor(DraftAuthor("issuer", "author"))

    with pytest.raises(failure_type) as raised:
        await inspection.check_exact_pair(author, uuid4(), uuid4(), uuid4())

    assert raised.value is failure
