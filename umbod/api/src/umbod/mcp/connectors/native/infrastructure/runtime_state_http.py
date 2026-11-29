from umbod.core.network.http import (
    AsyncHttpClient,
    HttpRedirectPolicy,
    HttpRequest,
    NoHttpBody,
)

RUNTIME_STATE_HTTP_TIMEOUT_SECONDS = 10.0


class RuntimeStateHttpError(RuntimeError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"Runtime state GET failed with HTTP {status_code}")
        self.status_code = status_code


async def get_runtime_state_body(client: AsyncHttpClient, url: str) -> bytes:
    request = HttpRequest(
        method="GET",
        url=url,
        headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        query={},
        body=NoHttpBody(),
        timeout=RUNTIME_STATE_HTTP_TIMEOUT_SECONDS,
        redirects=HttpRedirectPolicy.CLIENT_DEFAULT,
    )
    async with client.stream(request) as response:
        if not 200 <= response.status_code < 300:
            raise RuntimeStateHttpError(response.status_code)
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
        return bytes(body)


async def get_optional_runtime_state_body(
    client: AsyncHttpClient, url: str
) -> bytes | None:
    try:
        return await get_runtime_state_body(client, url)
    except RuntimeStateHttpError as error:
        if error.status_code == 404:
            return None
        raise
