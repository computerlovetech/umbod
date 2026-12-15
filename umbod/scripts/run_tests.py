from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

TEST_MODULES: dict[str, str] = {
    "all": "tests",
    "cli": "tests/umbod/cli",
    "config": "tests/umbod/config",
    "core": "tests/umbod/core",
    "hosting": "tests/umbod/hosting",
    "infrastructure": "tests/umbod/infrastructure",
    "mcp": "tests/umbod/mcp",
    "rest": "tests/umbod/rest",
    "messaging": "tests/messaging",
    "deployment": "tests/deployment",
}


class ProcessRunner(Protocol):
    def __call__(
        self, command: Sequence[str], *, cwd: Path, check: bool,
        capture_output: bool, text: bool,
    ) -> subprocess.CompletedProcess[str]: ...


def result_output(output: str) -> str:
    retained_lines: list[str] = []
    report_started = False
    for line in output.splitlines(keepends=True):
        plain_line = re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip("\r\n")
        if plain_line.startswith("==="):
            report_started = True
        if not report_started and re.fullmatch(r"[.FEfsxXR]+(?:[ \t]+\[[ \t]*\d+%\])?[ \t]*", plain_line):
            continue
        retained_lines.append(line)
    return "".join(retained_lines)


def run_pytest(arguments: Sequence[str], runner: ProcessRunner) -> subprocess.CompletedProcess[str]:
    return runner(
        ["uv", "run", "--locked", *arguments],
        cwd=Path(__file__).resolve().parents[1] / "api", check=False, capture_output=True, text=True,
    )


def run_with_cpu(
    arguments: Sequence[str], runner: ProcessRunner,
) -> tuple[subprocess.CompletedProcess[str], str]:
    import json
    import resource
    import tempfile
    import time
    from collections import Counter

    with tempfile.TemporaryDirectory() as directory:
        plugin = Path(__file__).with_name("umbod_pytest_cpu.py").resolve()
        command = ["python", str(plugin), "-p", plugin.stem, f"--cpu-directory={directory}", *arguments]
        start = time.perf_counter()
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        result = run_pytest(command, runner)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        wall = time.perf_counter() - start
        user = after.ru_utime - before.ru_utime
        system = after.ru_stime - before.ru_stime
        lines = [
            f"Process tree CPU: {user + system:.3f}s (user {user:.3f}s, system {system:.3f}s), wall {wall:.3f}s",
        ]
        groups: dict[str, Counter[str]] = {}
        for path in Path(directory).glob("*.json"):
            for group, samples in json.loads(path.read_text()).items():
                groups.setdefault(group, Counter()).update(samples)
        for group, totals in groups.items():
            lines.append(f"{group} (CPU seconds):")
            lines.extend(f"  {seconds:9.4f}  {name}" for name, seconds in totals.most_common(10))
        return result, "\n".join(lines) + "\n"


def main(arguments: Sequence[str], runner: ProcessRunner = subprocess.run) -> int:
    parser = argparse.ArgumentParser(
        description="Run Python pytest tests for a backend source module.",
        usage="%(prog)s [--analyse] [--cpu] module [pytest arguments]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        epilog=(
            "Defaults: uv run --locked pytest with quiet output (-q), four\n"
            "workers (-n 4), and work-stealing (--dist=worksteal).\n"
            "Tests run from umbod/api regardless of the caller's working directory.\n"
            "Coverage is off unless --cov is supplied.\n"
            "Output is buffered until the test process finishes; progress lines are omitted.\n"
            "Additional pytest arguments follow the module; paths are relative to umbod/api.\n"
            "Arguments after -- are forwarded unchanged to pytest.\n"
            "Analysis shows the 10 slowest setup, call, or teardown phases taking at\n"
            "least 0.01s (--durations=10 --durations-min=0.01), sorted slowest first.\n"
            "These are individual phase timings, not accumulated fixture costs.\n"
            "With --cpu, child CPU is charged to the phase that waits for the child.\n"
            "Process totals also include startup, collection and runner overhead.\n"
            "Forwarded pytest arguments can override these defaults."
        ),
    )
    parser.add_argument("module", choices=TEST_MODULES, help="Required backend module; all selects the complete suite.")
    parser.add_argument(
        "--analyse", action="store_true",
        help="Report the slowest test phases; accepted before or after the module.",
    )
    parser.add_argument(
        "--cpu", action="store_true",
        help="Report POSIX process tree CPU and wall time, phase totals and top 10 files, test families and fixture setups.",
    )
    options, pytest_args = parser.parse_known_args(arguments)
    if options.cpu and os.name != "posix":
        parser.error("--cpu requires POSIX process accounting.")
    if pytest_args[:1] == ["--"]:
        pytest_args = pytest_args[1:]
    analysis_args = ["--durations=10", "--durations-min=0.01"] if options.analyse else []
    command = [
        TEST_MODULES[options.module],
        "-q", "-n", "4", "--dist=worksteal", *analysis_args, *pytest_args,
    ]
    try:
        if options.cpu:
            result, report = run_with_cpu(command, runner)
        else:
            result = run_pytest(["pytest", *command], runner)
            report = ""
        sys.stdout.write(result_output(result.stdout) + report)
        sys.stderr.write(result.stderr)
        return result.returncode
    except FileNotFoundError:
        parser.exit(127, "uv is required but was not found on PATH.\n")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
