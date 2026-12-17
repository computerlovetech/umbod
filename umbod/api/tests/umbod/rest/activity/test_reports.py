from datetime import datetime, timedelta

import pytest

from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable
from umbod.core.telemetry.genai import Activity, Evidence, Fact, Harness, Kind, Outcome, UNAVAILABLE
from umbod.core.telemetry.genai.usage import standard_usage
from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection
from umbod.rest.activity.deps import get_activity_clock
from umbod.rest.telemetry.dependencies import get_analytics_reader

from .conftest import BASE, NOW, ActivityApi

_WINDOW = {"from": (NOW - timedelta(days=1)).isoformat(), "to": NOW.isoformat()}


class Projections:
    def __init__(self) -> None:
        self.size = 2
        self.offline = False
        self.now = NOW

    def clock(self) -> datetime:
        return self.now

    async def projection(self, owner: OwnerScope, watermark: int) -> ReportProjection:
        if self.offline:
            raise TelemetryAnalyticsUnavailable("private database address")
        size = min(watermark, self.size)
        activities = []
        for index in range(size):
            at = int(NOW.timestamp() - 2) * 10**9
            source = Evidence(owner.owner_id, "instance", Harness("fourth", "Fourth", "terminal", "1"), str(index), 0, at, "", "")
            fact = Fact(Kind.CHAT, Outcome.SUCCESS, (
                ("gen_ai.conversation.id", "private conversation"), ("gen_ai.request.model", "nova"),
                ("gen_ai.prompt", "private prompt"),
            ), standard_usage({"gen_ai.usage.input_tokens": 0}))
            activities.append(Activity(source.scoped_id("request", str(index)), source, at, "event", UNAVAILABLE, UNAVAILABLE, "1", fact))
        return ReportProjection(tuple(activities), (), size, str(size))


@pytest.fixture
def projections(unseeded_api: ActivityApi) -> Projections:
    store = Projections()
    overrides = unseeded_api.personal_app.dependency_overrides
    overrides[get_analytics_reader] = lambda: store
    overrides[get_activity_clock] = lambda: store.clock
    return store


def test_discovery_summary_conversation_and_safe_detail(unseeded_api: ActivityApi, projections: Projections) -> None:
    api = unseeded_api
    headers = api.headers("alice")
    discovery = api.client.get(BASE + "/harnesses", headers=headers)
    assert discovery.status_code == 200
    assert discovery.json()["items"][0]["display_name"] == "Fourth"
    params = {**_WINDOW, "snapshot": discovery.json()["snapshot"], "harness": "fourth"}
    response = api.client.get(BASE + "/summary", headers=headers, params={**params, "group_by": "model"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["totals"]["usage"]["input_tokens"]["value"] == 0
    assert response.json()["items"][0]["totals"]["operations"] == projections.size
    page = api.client.get(BASE + "/conversations", headers=headers, params={**params, "q": "FOUR"}).json()
    conversation = page["items"][0]["id"]
    path = BASE + "/conversations/" + conversation
    assert api.client.get(path, headers=headers, params=params).json()["conversation"] == page["items"][0]
    assert api.client.get(path, headers=api.headers("bob"), params=_WINDOW).status_code == 404
    timeline = api.client.get(BASE + "/operations", headers=headers, params={**params, "conversation_id": conversation, "order": "asc"})
    assert "private" not in timeline.text
    item = timeline.json()["items"][0]
    detail = BASE + "/operations/" + item["id"]
    result = api.client.get(detail, headers=headers)
    assert result.json()["operation"] == item
    assert "private" not in result.text
    assert api.client.get(detail, headers=api.headers("bob")).status_code == 404


def test_snapshot_is_owner_scoped_stable_and_expires(unseeded_api: ActivityApi, projections: Projections) -> None:
    api = unseeded_api
    headers = api.headers("alice")
    path = BASE + "/operations"
    first = api.client.get(path, headers=headers, params={**_WINDOW, "limit": 1}).json()
    params = {**_WINDOW, "snapshot": first["snapshot"], "cursor": first["next_cursor"]}
    projections.size += 1
    last = api.client.get(path, headers=headers, params=params).json()
    assert len(last["items"]) == 1
    assert first["items"][0]["id"] < last["items"][0]["id"]
    assert last["next_cursor"] is None
    assert api.client.get(path, headers=headers, params={**params, "harness": "fourth"}).status_code == 422
    assert api.client.get(path, headers=api.headers("bob"), params=params).status_code == 422
    projections.now += timedelta(minutes=15)
    assert api.client.get(path, headers=headers, params=params).status_code == 410


def test_report_rejects_bad_filters_before_storage(unseeded_api: ActivityApi, projections: Projections) -> None:
    api = unseeded_api
    path = BASE + "/summary"
    projections.offline = True
    assert api.client.get(path, params=_WINDOW).status_code == 401
    for extra in ({"model": "nova"}, {"owner": "alice"}, {"variant": "cli"}, {"from": _WINDOW["to"]}):
        assert api.client.get(path, headers=api.headers("alice"), params={**_WINDOW, **extra}).status_code == 422
    response = api.client.get(path, headers=api.headers("alice"), params=_WINDOW)
    assert response.status_code == 503
    assert "private" not in response.text
