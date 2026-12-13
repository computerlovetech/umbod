import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from types import FrameType


STATE = Path("/exposure")
REQUEST = STATE / "requested"
SETTING = "UMBOD_MCP_TOOL_EXPOSURE"


def requested_mode() -> str:
    return REQUEST.read_text() if REQUEST.exists() else os.environ[SETTING]


def supervise(worker: str, command: list[str]) -> int:
    stopping = False

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    while not stopping:
        mode = requested_mode()
        with subprocess.Popen(command, env={**os.environ, SETTING: mode}) as process:
            (STATE / worker).write_text(mode)
            while not stopping and requested_mode() == mode:
                if process.poll() is not None:
                    return process.returncode
                time.sleep(0.2)
            process.terminate()
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
    return 0


def listening(port: int) -> bool:
    with socket.socket() as connection:
        connection.settimeout(1)
        return connection.connect_ex(("127.0.0.1", port)) == 0


def switch(mode: str) -> None:
    if mode not in ("deferred", "codemode"):
        raise ValueError(mode)
    pending = STATE / "pending"
    pending.write_text(mode)
    pending.replace(REQUEST)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if all((STATE / worker).read_text() == mode for worker in ("api", "api-b", "mcp", "mcp-b")):
            if all(listening(port) for port in (8000, 8015, 8011, 8013, 8017, 8018)):
                return
        time.sleep(0.2)
    raise TimeoutError(f"Core workers did not start in {mode} mode")


if __name__ == "__main__":
    if sys.argv[1] == "switch":
        switch(sys.argv[2])
    else:
        sys.exit(supervise(sys.argv[1], sys.argv[2:]))
