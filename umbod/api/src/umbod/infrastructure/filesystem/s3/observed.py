from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from sys import exc_info

from umbod.core.signals import SignalPublisher

from .diagnostics import S3Failure, observe
from .edge import ClientProvider, ResponseBody, S3Client


class _ObservedBody:
    def __init__(self, body: ResponseBody, failures: SignalPublisher[S3Failure]) -> None:
        self._body = body
        self._failures = failures

    async def read(self, amount: int) -> bytes:
        with observe(self._failures, "read_body"):
            return await self._body.read(amount)

    def close(self) -> None:
        with observe(self._failures, "close_body"):
            self._body.close()


class _ObservedClient:
    def __init__(self, client: S3Client, failures: SignalPublisher[S3Failure]) -> None:
        self._client = client
        self._failures = failures

    async def generate_presigned_url(self, operation: str, **kwargs: object) -> str:
        with observe(self._failures, "presign_get" if operation == "get_object" else "presign_put"):
            return await self._client.generate_presigned_url(operation, **kwargs)

    async def head_object(self, **kwargs: object) -> object:
        with observe(self._failures, "head_object"):
            return await self._client.head_object(**kwargs)

    async def put_object(self, **kwargs: object) -> object:
        with observe(self._failures, "put_object"):
            return await self._client.put_object(**kwargs)

    async def get_object(self, **kwargs: object) -> object:
        with observe(self._failures, "get_object"):
            response = await self._client.get_object(**kwargs)
        if isinstance(response, dict) and isinstance(body := response.get("Body"), ResponseBody):
            return {**response, "Body": _ObservedBody(body, self._failures)}
        return response

    async def create_multipart_upload(self, **kwargs: object) -> object:
        with observe(self._failures, "create_multipart_upload"):
            return await self._client.create_multipart_upload(**kwargs)

    async def upload_part(self, **kwargs: object) -> object:
        with observe(self._failures, "upload_part"):
            return await self._client.upload_part(**kwargs)

    async def complete_multipart_upload(self, **kwargs: object) -> object:
        with observe(self._failures, "complete_multipart_upload"):
            return await self._client.complete_multipart_upload(**kwargs)

    async def abort_multipart_upload(self, **kwargs: object) -> object:
        with observe(self._failures, "abort_multipart_upload"):
            return await self._client.abort_multipart_upload(**kwargs)


class ObservedClientProvider:
    def __init__(self, provider: ClientProvider, failures: SignalPublisher[S3Failure]) -> None:
        self._provider = provider
        self._failures = failures

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[S3Client]:
        with observe(self._failures, "open_client"):
            context = self._provider()
            client = await context.__aenter__()
        try:
            yield _ObservedClient(client, self._failures)
        except BaseException:
            with observe(self._failures, "close_client"):
                suppressed = await context.__aexit__(*exc_info())
            if not suppressed:
                raise
        else:
            with observe(self._failures, "close_client"):
                await context.__aexit__(None, None, None)
