from __future__ import annotations

import inspect
import json
import os
import resource
from collections import Counter
from collections.abc import Generator
from pathlib import Path

import pytest


def cpu_seconds() -> float:
    current = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return current.ru_utime + current.ru_stime + children.ru_utime + children.ru_stime


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--cpu-directory", type=Path, required=True)


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(CpuProfile(config.getoption("cpu_directory")))


class CpuProfile:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.phases: Counter[str] = Counter()
        self.files: Counter[str] = Counter()
        self.families: Counter[str] = Counter()
        self.fixtures: Counter[str] = Counter()

    def phase(self, item: pytest.Item, name: str) -> Generator[None, object, object]:
        start = cpu_seconds()
        try:
            return (yield)
        finally:
            elapsed = cpu_seconds() - start
            self.phases[name] += elapsed
            self.files[item.nodeid.partition("::")[0]] += elapsed
            self.families[item.nodeid.partition("[")[0]] += elapsed

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> Generator[None, object, object]:
        return (yield from self.phase(item, "setup"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, object, object]:
        return (yield from self.phase(item, "call"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item: pytest.Item) -> Generator[None, object, object]:
        return (yield from self.phase(item, "teardown"))

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_fixture_setup(
        self, fixturedef: pytest.FixtureDef, request: pytest.FixtureRequest,
    ) -> Generator[None, object, object]:
        function = inspect.unwrap(fixturedef.func)
        code = getattr(function, "__code__", None)
        source = os.path.relpath(code.co_filename, request.config.rootpath) if code else function.__module__
        key = f"{source}::{fixturedef.argname}"
        start = cpu_seconds()
        try:
            return (yield)
        finally:
            self.fixtures[key] += cpu_seconds() - start

    def pytest_sessionfinish(self) -> None:
        if self.phases:
            path = self.directory / f"{os.getpid()}.json"
            path.write_text(json.dumps({
                "Phases": self.phases,
                "Top files": self.files,
                "Top test families": self.families,
                "Top fixture setups (inclusive)": self.fixtures,
            }))


if __name__ == "__main__":
    raise SystemExit(pytest.main())
