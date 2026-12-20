import pytest

from tests.deployment.compose import render_authentication_compose


@pytest.fixture(scope="session")
def default_compose_json() -> str:
    return render_authentication_compose({})
