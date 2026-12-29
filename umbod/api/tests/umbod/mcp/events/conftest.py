from functools import partial

import pytest

from tests.umbod.mcp.test_public_group_membership import persistence as persistence
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure.mcp.server.compatibility import ServerCompatibility

from .webhook_receiver import Receiver, receiver as receiver
from .wire import Replica, WebhookReplica, create_replica, create_webhook_replica, event_settings as event_settings


@pytest.fixture
def replica(event_settings: AppConfig, persistence: PersistenceRuntime) -> Replica:
    return partial(create_replica, event_settings, persistence)


@pytest.fixture
def manual_replica(event_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver) -> WebhookReplica:
    return partial(create_webhook_replica, event_settings, persistence, receiver.ssl_context)


@pytest.fixture
def native_replica(event_settings: AppConfig, persistence: PersistenceRuntime, receiver: Receiver) -> WebhookReplica:
    return partial(
        create_webhook_replica, event_settings, persistence, receiver.ssl_context, compatibility=ServerCompatibility(),
    )
