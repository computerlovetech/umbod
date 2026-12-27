from fastapi import FastAPI

from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.authentication.authorization import JwtVerifier
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories


def personal_application(settings: AppConfig, runtime: PersistenceRuntime, verifier: JwtVerifier) -> FastAPI:
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    return create_app_with_dependency_factories(factories, user_verifier=verifier)
