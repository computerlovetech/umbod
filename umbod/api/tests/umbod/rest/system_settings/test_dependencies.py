import pytest

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.rest.system_settings.dependencies import AuthorizedSettings

from .conftest import FailingReadiness


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [OSError("storage failure"), PersistenceStartupError("startup failure")])
async def test_readiness_translates_storage_errors(failure: Exception) -> None:
    settings = AuthorizedSettings("administrator", object(), FailingReadiness(failure))
    with pytest.raises(SettingsStorageUnavailable):
        await settings.ensure_ready()


@pytest.mark.asyncio
async def test_unexpected_readiness_error_is_not_treated_as_storage_unavailability() -> None:
    failure = RuntimeError("readiness programming defect")
    settings = AuthorizedSettings("administrator", object(), FailingReadiness(failure))
    with pytest.raises(RuntimeError) as caught:
        await settings.ensure_ready()
    assert caught.value is failure
