from asyncio import create_task, sleep, timeout
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from socket import socket

import uvicorn
from fastmcp.client.transports import StreamableHttpTransport
from starlette.applications import Starlette


@asynccontextmanager
async def streaming_transport(app: Starlette, bearer: str) -> AsyncIterator[StreamableHttpTransport]:
    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        task = create_task(server.serve(sockets=[listener]))
        try:
            async with timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("MCP HTTP failed to start")
                    await sleep(0.01)
            yield StreamableHttpTransport(
                f"http://127.0.0.1:{listener.getsockname()[1]}/mcp",
                headers={"Authorization": f"Bearer {bearer}"},
            )
        finally:
            server.should_exit = True
            await task
