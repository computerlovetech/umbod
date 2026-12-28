import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastmcp_events import webhook_delivery
from fastmcp_events.registration import EventRegistration
from fastmcp_events.webhook_delivery import WebhookDelivery
from fastmcp_events.webhooks import SUBSCRIPTION_ID_HEADER, new_webhook_secret, verify_webhook

from umbod.core.messaging import (
    ChannelFeed, DatabaseRoutedEventStream, EventUser, PrivateInbox, PublishRoutedEvent, RoutedEvent, UserEventOrigin,
)
from umbod.core.persistence import PersistenceRuntime

from .wire import INBOX, ISSUER, request


@dataclass(frozen=True)
class Delivery:
    subscription_id: str
    message_id: str
    body: dict[str, Any]


class Receiver:
    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.secret = new_webhook_secret()
        self.url = "https://1.1.1.1/events"
        self.posts: list[Delivery] = []
        self.status = 200
        self.now = datetime.now(UTC)
        self._completed: asyncio.Queue[WebhookDelivery] = asyncio.Queue()
        deliver = WebhookDelivery.deliver

        async def record_pass(sender: WebhookDelivery, registrations: Mapping[str, EventRegistration]) -> None:
            sender.interval = 3600
            await deliver(sender, registrations)
            self._completed.put_nowait(sender)

        async def receive(transport: httpx2.AsyncHTTPTransport, request: httpx2.Request) -> httpx2.Response:
            body = verify_webhook(self.secret, request.headers, await request.aread())
            self.posts.append(Delivery(request.headers[SUBSCRIPTION_ID_HEADER], request.headers["webhook-id"], body))
            if self.status == 302:
                return httpx2.Response(302, headers={"Location": "https://127.0.0.1/redirect"})
            return httpx2.Response(self.status, json={"challenge": body.get("challenge")} if self.status == 200 else {})

        patch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", receive)
        patch.setattr(WebhookDelivery, "deliver", record_pass)
        patch.setattr(webhook_delivery, "_now", self._time)

    def _time(self) -> datetime:
        return self.now

    async def started(self) -> WebhookDelivery:
        self._sender = await asyncio.wait_for(self._completed.get(), timeout=10)
        return self._sender

    async def send(self) -> None:
        self.now += timedelta(minutes=3)
        self._sender.wake()
        await self.started()

    async def subscribe(
        self, client: httpx2.AsyncClient, name: str = INBOX, *, bearer: str = "member", **params: object,
    ) -> dict[str, Any]:
        response = await request(client, "events/subscribe", {
            "name": name, "arguments": {}, "delivery": {"mode": "webhook", "url": self.url, "secret": self.secret},
            **params,
        }, **{"mcp-name": name, "authorization": f"Bearer {bearer}"})
        return response.json()

    async def cancel(self, client: httpx2.AsyncClient, bearer: str = "member") -> dict[str, Any]:
        response = await request(client, "events/unsubscribe", {
            "name": INBOX, "arguments": {}, "delivery": {"url": self.url},
        }, **{"mcp-name": INBOX, "authorization": f"Bearer {bearer}"})
        return response.json()


_MEMBER = PrivateInbox(user=EventUser(issuer=ISSUER, subject="member"))
OTHER = PrivateInbox(user=EventUser(issuer=ISSUER, subject="outsider"))


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch) -> Receiver:
    return Receiver(monkeypatch)


async def publish(
    runtime: PersistenceRuntime, kind: str, destination: PrivateInbox | ChannelFeed = _MEMBER,
) -> None:
    event = RoutedEvent(
        origin=UserEventOrigin(user=OTHER.user), event_type=kind, payload={"value": kind}, occurred_at=datetime.now(UTC),
    )
    await DatabaseRoutedEventStream(runtime.database).publish(PublishRoutedEvent(
        event=event, destinations=frozenset({destination}),
    ))
