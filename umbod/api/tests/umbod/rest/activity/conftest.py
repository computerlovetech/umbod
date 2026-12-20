import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.personal_applications import personal_application
from tests.support.telemetry_runtime import InMemoryTelemetryAnalyticsRuntime
from umbod.config import AppConfig
from umbod.core.activity.collection import CollectionQuery, ReceiptBucket
from umbod.core.activity.ports import CollectionReader
from umbod.core.persistence import PersistenceRuntime
from umbod.core.telemetry.analytics import TelemetryAnalyticsRuntime, analytics_owner_id
from umbod.infrastructure import create_disabled_analytics_runtime, create_rest_metrics_recorder
from umbod.rest.activity.deps import get_activity_clock
from umbod.rest.authentication.verifiers import ProductionJwksJwtVerifier
from umbod.rest.main import create_app_with_shared_persistence

ISSUER = "https://activity.identity.test/"
NOW = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
BASE = "/api/me/activity"
ADMIN = "/api/admin/activity"


@dataclass(frozen=True)
class ActivityApi:
    client: TestClient
    personal_app: FastAPI
    signing_key: rsa.RSAPrivateKey
    settings: AppConfig
    persistence: PersistenceRuntime

    @property
    def admin_app(self) -> FastAPI:
        root = self.client.app
        assert isinstance(root, FastAPI)
        app = next(route.app for route in root.routes if isinstance(route, Mount) and route.path == "/api/admin")
        assert isinstance(app, FastAPI)
        return app

    def admin_headers(self, subject: str = "alice") -> dict[str, str]:
        return self.headers(subject, groups=(self.settings.admin_authentication.required_membership,))

    def headers(
        self, subject: str, issuer: str = ISSUER, groups: tuple[str, ...] = ("members",),
    ) -> dict[str, str]:
        token = jwt.encode(
            {"iss": issuer, "sub": subject, "aud": "api", "exp": int(time()) + 600, "groups": groups},
            self.signing_key, algorithm="RS256", headers={"kid": "activity-key"},
        )
        return {"Authorization": "Bearer " + token}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    return AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "jwt", "environment": "production", "jwks_url": ISSUER + "jwks"},
        oidc={"issuer_url": ISSUER, "audience": "api"},
    )


def _verifier(key: rsa.RSAPrivateKey) -> ProductionJwksJwtVerifier:
    verifier = ProductionJwksJwtVerifier(ISSUER + "jwks", ISSUER, "api")
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "activity-key"
    cache = verifier.jwks_client.jwk_set_cache
    assert cache is not None
    cache.put({"keys": [jwk]})
    return verifier


class FixtureCollectionReader:
    async def read_collection(self, query: CollectionQuery) -> tuple[ReceiptBucket, ...]:
        count = sum(
            quantity for subject, quantity in (("alice", 2), ("charlie", 1))
            if query.owner.includes(analytics_owner_id(ISSUER, subject))
        )
        if not count:
            return ()
        return tuple(
            ReceiptBucket(
                signal=signal, state="pending", count=count,
                first_receipt_at=query.window.start, last_receipt_at=query.window.end - timedelta(seconds=1),
            )
            for signal in query.signals
        )


class ActivityAnalyticsRuntime(InMemoryTelemetryAnalyticsRuntime):
    def create_collection_reader(self) -> CollectionReader:
        return FixtureCollectionReader()


def _clock() -> datetime:
    return NOW


def _provide_clock() -> Callable[[], datetime]:
    return _clock


@contextmanager
def _mounted_activity_api(
    settings: AppConfig, signing_key: rsa.RSAPrivateKey, persistence: PersistenceRuntime, analytics: TelemetryAnalyticsRuntime,
) -> Iterator[ActivityApi]:
    verifier = _verifier(signing_key)
    root = create_app_with_shared_persistence(
        persistence, analytics, create_rest_metrics_recorder(), settings, (),
        admin_verifier=verifier, user_verifier=verifier,
    )
    personal = next(route.app for route in root.routes if isinstance(route, Mount) and route.path == "/api/me")
    assert isinstance(personal, FastAPI)
    personal.dependency_overrides[get_activity_clock] = _provide_clock

    with TestClient(root) as client:
        assert client.portal is not None
        try:
            api = ActivityApi(client, personal, signing_key, settings, persistence)
            api.admin_app.dependency_overrides[get_activity_clock] = _provide_clock
            yield api
        finally:
            client.portal.call(analytics.shutdown)
            client.portal.call(persistence.shutdown)


@pytest.fixture
def unseeded_api(settings: AppConfig, signing_key: rsa.RSAPrivateKey) -> Iterator[ActivityApi]:
    persistence = create_inmemory_runtime()
    analytics = ActivityAnalyticsRuntime(persistence.database, persistence.readiness)
    with _mounted_activity_api(settings, signing_key, persistence, analytics) as activity_api:
        yield activity_api


@pytest.fixture
def disabled_harness_api(settings: AppConfig, signing_key: rsa.RSAPrivateKey) -> Iterator[ActivityApi]:
    with _mounted_activity_api(
        settings, signing_key, create_inmemory_runtime(), create_disabled_analytics_runtime(),
    ) as activity_api:
        yield activity_api


@pytest.fixture
def validation_api(settings: AppConfig, signing_key: rsa.RSAPrivateKey) -> Iterator[ActivityApi]:
    persistence = create_inmemory_runtime()
    root = personal_application(settings, persistence, _verifier(signing_key))
    personal = next(route.app for route in root.routes if isinstance(route, Mount) and route.path == "/api/me")
    assert isinstance(personal, FastAPI)
    personal.dependency_overrides[get_activity_clock] = _provide_clock
    with TestClient(root) as client:
        yield ActivityApi(client, personal, signing_key, settings, persistence)
