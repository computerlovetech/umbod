import os
import ssl
from collections.abc import Iterator

import httpx2
import pytest

from live_runtime_tests.support.policy import personal_policy_client as personal_policy_client


@pytest.fixture
def personal_provider() -> Iterator[httpx2.Client]:
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30, follow_redirects=False,
    ) as provider:
        yield provider
