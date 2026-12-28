import asyncio
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from tempfile import NamedTemporaryFile
from typing import Any

import httpx2
import pytest_asyncio
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastmcp_events.webhooks import (
    SUBSCRIPTION_ID_HEADER, WebhookVerificationError, new_webhook_secret, verify_webhook,
)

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
    def __init__(self, ssl_context: ssl.SSLContext) -> None:
        self.secret = new_webhook_secret()
        self.ssl_context = ssl_context
        self.url: str
        self.posts: list[Delivery] = []
        self.attempts: list[str] = []
        self.tls_started = asyncio.Event()
        self.status = 200
        self._arrival = asyncio.Event()

    async def wait_for_posts(self, count: int) -> None:
        async with asyncio.timeout(10):
            while len(self.posts) < count:
                self._arrival.clear()
                await self._arrival.wait()

    async def receive(self, incoming: web.Request) -> web.Response:
        self.attempts.append(incoming.path)
        if incoming.path != "/events" or incoming.method != "POST":
            return web.Response(status=404)
        try:
            body = verify_webhook(self.secret, incoming.headers, await incoming.read())
        except WebhookVerificationError:
            return web.Response(status=401)
        self.posts.append(Delivery(incoming.headers[SUBSCRIPTION_ID_HEADER], incoming.headers["webhook-id"], body))
        self._arrival.set()
        if self.status == 302:
            return web.Response(status=302, headers={"Location": "/redirect"})
        return web.json_response({"challenge": body.get("challenge")} if self.status == 200 else {}, status=self.status)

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


_LOOPBACK = IPv4Address("127.0.0.1")


def _tls_contexts() -> tuple[ssl.SSLContext, ssl.SSLContext]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, str(_LOOPBACK))])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(_LOOPBACK)]), critical=False)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with NamedTemporaryFile() as chain:
        chain.write(certificate)
        chain.write(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
        chain.flush()
        server.load_cert_chain(chain.name)
    return server, ssl.create_default_context(cadata=certificate.decode("ascii"))


@pytest_asyncio.fixture
async def receiver() -> AsyncIterator[Receiver]:
    server, client = _tls_contexts()
    endpoint = Receiver(client)
    def record_client_hello(socket: ssl.SSLSocket, name: str | None, context: ssl.SSLContext) -> None:
        endpoint.tls_started.set()

    server.sni_callback = record_client_hello
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", endpoint.receive)
    runner = web.AppRunner(app, shutdown_timeout=2, auto_decompress=False)
    try:
        await runner.setup()
        await web.TCPSite(runner, str(_LOOPBACK), 0, ssl_context=server).start()
        endpoint.url = f"https://{_LOOPBACK}:{runner.addresses[0][1]}/events"
        yield endpoint
    finally:
        await runner.cleanup()


async def publish(
    runtime: PersistenceRuntime, kind: str, destination: PrivateInbox | ChannelFeed = _MEMBER,
) -> None:
    event = RoutedEvent(
        origin=UserEventOrigin(user=OTHER.user), event_type=kind, payload={"value": kind}, occurred_at=datetime.now(UTC),
    )
    await DatabaseRoutedEventStream(runtime.database).publish(PublishRoutedEvent(
        event=event, destinations=frozenset({destination}),
    ))
