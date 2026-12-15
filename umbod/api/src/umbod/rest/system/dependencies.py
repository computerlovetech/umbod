from typing import Annotated

from fastapi import Depends
from messaging.ports import EventStream

from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


def get_event_stream(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> EventStream | None:
    return dependency_factories.event_stream.create()
