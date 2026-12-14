import asyncio
import re
from email import policy
from email.parser import BytesParser
from pathlib import Path
from runpy import run_path
from typing import Any

from pydantic_monty import AsyncMonty, ExternalModule, MountDir

from umbod_sdk.connectors.api.http import (
    HttpBinaryRequest, HttpMultipartRequest, HttpRequest, HttpRequestBoundary, RawHttpResponse,
)
from umbod_sdk.connectors.api.manifest import validate_manifest_schemas
from umbod_sdk.connectors.http import HttpContext


CONNECTOR_FILE = Path(__file__).with_name("fixtures") / "portable_transfer.py"


class DocumentTransport:
    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        if request.path == ("original",):
            return RawHttpResponse(
                200, b"\x00\x01\xff", content_type='Application/PDF; version="a;b"',
                headers=(("etag", "v1"), ("Set-Cookie", "private")),
            )
        return RawHttpResponse(204, b"")


def test_forwarding_a_download_in_cpython_and_monty(sdk_mount: MountDir) -> None:
    namespace = run_path(str(CONNECTOR_FILE))
    manifest = namespace["connector"].manifest()
    assert manifest["manifest_version"] == 2
    assert manifest["http_operations"] == namespace["operations"]
    transport = DocumentTransport()
    boundary = HttpRequestBoundary(
        targets=manifest["http_targets"], operations=manifest["http_operations"], transport=transport,
    )

    async def verify() -> None:
        local = await namespace["forward"](configuration={}, context=HttpContext(dispatch=boundary.dispatch))
        modules = {"http_binding": ExternalModule({"dispatch": boundary.dispatch})}
        async with AsyncMonty() as pool, pool.checkout(external_modules=modules) as session:
            await session.feed_run("import umbod_sdk.connectors.http", mount=sdk_mount, cwd="/sdk")
            await session.feed_run(CONNECTOR_FILE.read_text())
            assert validate_manifest_schemas(await session.feed_run("connector.manifest()")) == manifest
            sandbox = await session.feed_run(
                "from http_binding import dispatch\n"
                "context = HttpContext(dispatch=dispatch)\n"
                "await forward(configuration={}, context=context)"
            )
        assert local == sandbox == {
            "download": {
                "status": 200, "headers": {"ETag": "v1"},
                "body": {"kind": "binary", "media_type": "application/pdf", "value": "AAH/", "size": 3},
            },
            "copy": {"status": 204, "body": {"kind": "no_content"}},
            "submit": {"status": 204, "body": {"kind": "no_content"}},
        }

    asyncio.run(verify())
    assert len(transport.requests) == 6
    boundaries: set[str] = set()
    for start in (0, 3):
        download, copy, submit = transport.requests[start:start + 3]
        assert download == HttpRequest("api", "GET", ("original",), (), "binary", response_headers=("ETag",))
        assert copy == HttpBinaryRequest("api", "PUT", ("copy",), (), "status", body=b"\x00\x01\xff", media_type="application/pdf")
        assert isinstance(submit, HttpMultipartRequest)
        assert (submit.method, submit.path, submit.response_mode) == ("POST", ("submit",), "status")
        assert re.fullmatch("[0-9a-f]{48}", submit.boundary)
        boundaries.add(submit.boundary)
        delimiter = b"--" + submit.boundary.encode("ascii")
        assert submit.body.startswith(delimiter + b"\r\n")
        assert submit.body.endswith(b"\r\n" + delimiter + b"--\r\n")
        assert b"\n" not in submit.body.replace(b"\r\n", b"")
        content_type = f"Content-Type: multipart/form-data; boundary={submit.boundary}\r\n\r\n"
        message = BytesParser(policy=policy.default).parsebytes(content_type.encode("ascii") + submit.body)
        assert not message.defects
        assert [
            (part.get_content_disposition(), part.get_param("name", header="Content-Disposition"),
             part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
            for part in message.iter_parts()
        ] == [
            ("form-data", "tag", None, "text/plain", b"a"),
            ("form-data", "tag", None, "text/plain", b"b"),
            ("form-data", "tag", None, "text/plain", "blå +%".encode()),
            ("form-data", "document", "a.pdf", "application/pdf", b"\x00\x01\xff"),
            ("form-data", "thumbnail[]", "preview 1.png", "image/png", b"\x89P"),
        ]
        assert b"\r\n\r\n\x00\x01\xff\r\n" in submit.body
    assert len(boundaries) == 2


def test_guest_cannot_override_transfer_metadata_or_mix_bodies(sdk_mount: MountDir) -> None:
    async def unexpected_dispatch(request: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("Invalid arguments reached dispatch")

    async def verify() -> None:
        context = HttpContext(dispatch=unexpected_dispatch)
        modules = {"http_binding": ExternalModule({"dispatch": unexpected_dispatch})}
        async with AsyncMonty() as pool, pool.checkout(external_modules=modules) as session:
            await session.feed_run("import umbod_sdk.connectors.http", mount=sdk_mount, cwd="/sdk")
            await session.feed_run(
                "from umbod_sdk.connectors.http import HttpContext\n"
                "from http_binding import dispatch\n"
                "context = HttpContext(dispatch=dispatch)"
            )
            multipart = {"fields": {}, "files": {"document": {"filename": "a.pdf", "base64": ""}}}
            for options in (
                {"binary_body": None}, {"multipart_body": {}}, {"multipart_body": multipart | {"boundary": "guest"}},
                {"binary_body": "", "json_body": None}, {"binary_body": "", "form_body": {}},
                {"binary_body": "", "multipart_body": multipart}, {"multipart_body": multipart, "form_body": {}},
                {"binary_body": "", "request_media_type": "text/plain"}, {"response_media_type": "text/plain"},
            ):
                local = await context.call("copy", path={}, query={}, **options)
                sandbox = await session.feed_run(f"await context.call('copy', path={{}}, query={{}}, **{options!r})")
                assert local == sandbox == {"error": "invalid_request"}

    asyncio.run(verify())
