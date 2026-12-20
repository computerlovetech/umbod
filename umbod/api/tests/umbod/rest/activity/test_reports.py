from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable, analytics_owner_id
from umbod.core.telemetry.genai import Activity, Evidence, Fact, Harness, Kind, Outcome, UNAVAILABLE
from umbod.core.telemetry.genai.usage import standard_usage
from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection
from umbod.rest.activity.deps import get_activity_clock
from umbod.rest.telemetry.dependencies import get_analytics_reader

from .conftest import ADMIN, BASE, ISSUER, NOW, ActivityApi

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
            source = Evidence(
                analytics_owner_id(ISSUER, "alice"), "instance", Harness("fourth", "Fourth", "terminal", "1"),
                str(index), 0, at, "", "",
            )
            fact = Fact(Kind.CHAT, Outcome.SUCCESS, (
                ("gen_ai.conversation.id", "private conversation"), ("gen_ai.request.model", "nova"),
                ("gen_ai.prompt", "private prompt"),
            ), standard_usage({"gen_ai.usage.input_tokens": 0}))
            for subject, variant in (("alice", "terminal"), ("bob", "web"), ("", "anonymous")):
                evidence = replace(
                    source, owner=analytics_owner_id(ISSUER, subject) if subject else "unowned",
                    harness=replace(source.harness, variant=variant),
                )
                if owner.includes(evidence.owner):
                    activities.append(Activity(
                        evidence.scoped_id("request", str(index)), evidence, at, "event", UNAVAILABLE, UNAVAILABLE, "1", fact,
                    ))
        return ReportProjection(tuple(activities), (), size, str(size))


@pytest.fixture
def projections(unseeded_api: ActivityApi) -> Projections:
    store = Projections()
    for app in (unseeded_api.personal_app, unseeded_api.admin_app):
        app.dependency_overrides[get_analytics_reader] = lambda: store
        app.dependency_overrides[get_activity_clock] = lambda: store.clock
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


def test_admin_reports_combine_owned_activity_and_preserve_distinct_drilldowns(
    unseeded_api: ActivityApi, projections: Projections,
) -> None:
    api = unseeded_api
    headers = api.admin_headers()
    discovery = api.client.get(ADMIN + "/harnesses", headers=headers).json()
    assert discovery["items"][0]["variants"] == ["terminal", "web"]
    params = {**_WINDOW, "snapshot": discovery["snapshot"]}
    summary = api.client.get(ADMIN + "/summary", params={**params, "group_by": "model"}, headers=headers).json()
    assert summary["totals"]["operations"] == 2 * projections.size
    assert summary["items"][0]["totals"]["operations"] == 2 * projections.size
    personal = api.client.get(BASE + "/summary", params=_WINDOW, headers=headers).json()
    assert personal["totals"]["operations"] == projections.size
    conversations = api.client.get(ADMIN + "/conversations", params=params, headers=headers).json()["items"]
    assert len({item["id"] for item in conversations}) == 2
    for conversation in conversations:
        path = "/conversations/" + conversation["id"]
        assert api.client.get(ADMIN + path, params=params, headers=headers).json()["conversation"] == conversation
        timeline = api.client.get(
            ADMIN + "/operations", params={**params, "conversation_id": conversation["id"]}, headers=headers,
        ).json()["items"]
        assert len(timeline) == projections.size
        assert {item["variant"] for item in timeline} == {conversation["variant"]}
        detail = "/operations/" + timeline[0]["id"]
        result = api.client.get(ADMIN + detail, params={"snapshot": discovery["snapshot"]}, headers=headers)
        assert result.json()["operation"] == timeline[0]
        if conversation["variant"] == "web":
            assert api.client.get(BASE + path, params=_WINDOW, headers=headers).status_code == 404
            assert api.client.get(BASE + detail, headers=headers).status_code == 404


def test_admin_continuations_are_bound_to_scope_and_principal(
    unseeded_api: ActivityApi, projections: Projections,
) -> None:
    api = unseeded_api
    headers = api.admin_headers()
    path = "/operations"
    first = api.client.get(ADMIN + path, params={**_WINDOW, "limit": 1}, headers=headers).json()
    params = {**_WINDOW, "snapshot": first["snapshot"], "cursor": first["next_cursor"]}
    assert api.client.get(BASE + path, params=params, headers=headers).status_code == 422
    assert api.client.get(ADMIN + path, params=params, headers=api.admin_headers("bob")).status_code == 422
    projections.size += 1
    rest = api.client.get(ADMIN + path, params=params, headers=headers).json()["items"]
    assert len({item["id"] for item in first["items"] + rest}) == 4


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
