import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from wait_for_forwards import Forward, ProbeResult, curl, wait_for_forwards

READY = ProbeResult(True, "ready")


def forward(name: str) -> Forward:
    return Forward(name, os.getpid(), f"http://127.0.0.1/{name}")


def test_probes_overlap_and_retry_only_unready_endpoints() -> None:
    attempts: list[str] = []
    started = asyncio.Event()

    async def probe(endpoint: Forward) -> ProbeResult:
        attempts.append(endpoint.name)
        if endpoint.name == "api":
            await started.wait()
            return READY
        started.set()
        return ProbeResult(attempts.count("mcp") == 2, "starting")

    asyncio.run(wait_for_forwards([forward("api"), forward("mcp")], probe, core_only=False, timeout=3))

    assert attempts.count("api") == 1
    assert attempts.count("mcp") == 2


def test_shared_deadline_names_only_unready_endpoints_and_cancels_probes() -> None:
    cancelled: set[str] = set()

    async def probe(endpoint: Forward) -> ProbeResult:
        if endpoint.name == "api":
            return READY
        try:
            await asyncio.sleep(10)
            return READY
        finally:
            cancelled.add(endpoint.name)

    endpoints = [forward(name) for name in ("api", "mcp", "personal")]
    with pytest.raises(SystemExit, match=r"timed out.*mcp.*personal") as failure:
        asyncio.run(wait_for_forwards(endpoints, probe, core_only=False, timeout=0.1))

    assert "api" not in str(failure.value)
    assert cancelled == {"mcp", "personal"}


def test_dead_forward_aborts_even_during_another_endpoints_probe() -> None:
    with subprocess.Popen(["sleep", "10"]) as process:
        async def probe(_endpoint: Forward) -> ProbeResult:
            process.kill()
            process.wait()
            await asyncio.sleep(5)
            return READY

        endpoints = [forward("api"), Forward("otlp", process.pid, "http://127.0.0.1/ready")]
        with pytest.raises(SystemExit, match="port-forward exited: otlp"):
            asyncio.run(wait_for_forwards(endpoints, probe, core_only=True, timeout=1))


def test_worker_restart_probes_only_core_endpoints() -> None:
    visited: set[str] = set()

    async def probe(endpoint: Forward) -> ProbeResult:
        visited.add(endpoint.name)
        return READY

    core = {"api", "mcp", "admin-mcp", "api-b", "mcp-b"}
    endpoints = [forward(name) for name in core | {"personal", "otlp"}]
    asyncio.run(wait_for_forwards(endpoints, probe, core_only=True))

    assert visited == core


def test_readiness_failure_includes_last_curl_diagnostic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    command = tmp_path / "curl"
    command.write_text('#!/bin/sh\necho "HTTP 503" >&2\nexit 22\n')
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(SystemExit, match=r"api .*curl exit 22: HTTP 503"):
        asyncio.run(wait_for_forwards([forward("api")], curl, core_only=False, timeout=1))


def test_personal_probe_uses_ca_and_bounded_curl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    command = tmp_path / "curl"
    command.write_text('#!/bin/sh\n' + r'printf "%s\n" "$@" > "$0.args"')
    command.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("UMBOD_TEST_PERSONAL_CA", "test ca.crt")
    endpoint = Forward("personal", os.getpid(), "https://127.0.0.1/health")

    assert asyncio.run(curl(endpoint)).healthy
    arguments = (tmp_path / "curl.args").read_text().splitlines()
    for flag, value in (("--connect-timeout", "2"), ("--max-time", "5"), ("--cacert", "test ca.crt")):
        assert arguments[arguments.index(flag) + 1] == value
    assert arguments[-1] == endpoint.url
