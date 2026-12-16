from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import NamedTuple


class Forward(NamedTuple):
    name: str
    pid: int
    url: str


class ProbeResult(NamedTuple):
    healthy: bool
    detail: str


Probe = Callable[[Forward], Awaitable[ProbeResult]]


async def poll(endpoint: Forward, probe: Probe, failures: dict[Forward, str]) -> None:
    while True:
        result = await probe(endpoint)
        if result.healthy:
            return
        failures[endpoint] = result.detail
        await asyncio.sleep(1)


async def wait_for_forwards(
    forwards: list[Forward], probe: Probe, *, core_only: bool, timeout: float = 60
) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    failures: dict[Forward, str] = {}
    tasks = {
        asyncio.create_task(poll(endpoint, probe, failures)): endpoint
        for endpoint in forwards
        if not core_only or endpoint.name not in {"otlp", "personal"}
    }
    try:
        while True:
            for endpoint in forwards:
                try:
                    os.kill(endpoint.pid, 0)
                except ProcessLookupError:
                    raise SystemExit(f"kubectl port-forward exited: {endpoint.name} ({endpoint.url})") from None
            pending = [task for task in tasks if not task.done()]
            if not pending:
                await asyncio.gather(*tasks)
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                failed = ", ".join(
                    f"{endpoint.name} ({endpoint.url}): {failures.get(endpoint, 'probe pending')}"
                    for task, endpoint in tasks.items() if task in pending
                )
                raise SystemExit(f"Readiness timed out after {timeout}s: {failed}")
            await asyncio.wait(pending, timeout=min(remaining, 0.1))
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def curl(endpoint: Forward) -> ProbeResult:
    tls = ["--cacert", os.environ["UMBOD_TEST_PERSONAL_CA"]] if endpoint.name == "personal" else []
    process = await asyncio.create_subprocess_exec(
        "curl", "--disable", "--fail", "--silent", "--show-error", "--noproxy", "*", "--connect-timeout", "2", "--max-time", "5",
        *tls, endpoint.url, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, error = await process.communicate()
        detail = f"curl exit {process.returncode}: {error.decode(errors='replace').strip()}"
        return ProbeResult(process.returncode == 0, detail)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--forward", nargs=3, action="append", required=True, metavar=("NAME", "PID", "URL"))
    parser.add_argument("--core-only", action="store_true")
    args = parser.parse_args()
    forwards = [Forward(name, int(pid), url) for name, pid, url in args.forward]
    asyncio.run(wait_for_forwards(forwards, curl, core_only=args.core_only))


if __name__ == "__main__":
    main()
